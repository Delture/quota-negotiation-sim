"""Versioned non-secret model connections with durable, shared request accounting.

Secrets and real-call activation exist only in this process. A saved profile never
sends HTTP. ManagedGateway adds connection limits to the caller's run reservation.
"""
from copy import deepcopy
from contextlib import contextmanager
from decimal import Decimal
import json
import math
import re
import threading
from uuid import uuid4

from nego_v2.model_gateway import Gateway, GatewayError, _decimal
from nego_v2.storage_v2 import Conflict, dumps, digest, now


PUBLIC_FIELDS = frozenset(('name', 'protocol', 'base_url', 'model', 'auth_mode', 'fake_gateway',
    'timeout_s', 'retries', 'max_calls', 'max_cost', 'pricing', 'max_tokens', 'concurrency',
    'temperature', 'context_chars', 'strict_unknown', 'owner_max_calls'))
SECRET_FIELDS = frozenset(('api_key', 'extra_headers', 'live_enabled'))
DEFAULTS = dict(protocol='openai_chat_completions', auth_mode='api_key', timeout_s=10,
    retries=0, max_tokens=2048, concurrency=2, temperature=0,
    context_chars=24000, strict_unknown=False, fake_gateway=False)
TARGET_FIELDS = ('protocol', 'base_url', 'model', 'auth_mode', 'fake_gateway')


class ConnectionRegistry:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.secrets = {}
        self.credential_epochs = {}
        self.instances = {}
        self.slots = {}
        self.slot_condition = threading.Condition(self.lock)
        with self.store.transaction() as c:
            c.execute('CREATE TABLE IF NOT EXISTS g11_connections(id TEXT PRIMARY KEY,current_version INTEGER NOT NULL,disabled INTEGER NOT NULL DEFAULT 0,deleted INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS g11_connection_versions(connection_id TEXT NOT NULL,version INTEGER NOT NULL,config TEXT NOT NULL,config_hash TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(connection_id,version))')
            c.execute('CREATE TABLE IF NOT EXISTS g11_bindings(session_id TEXT NOT NULL,agent_id TEXT NOT NULL,connection_id TEXT NOT NULL,version INTEGER NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(session_id,agent_id))')
            c.execute('CREATE TABLE IF NOT EXISTS g11_connection_attempts(id TEXT PRIMARY KEY,connection_id TEXT NOT NULL,version INTEGER NOT NULL,owner_kind TEXT NOT NULL,owner_id TEXT NOT NULL,data TEXT NOT NULL)')
            c.execute('CREATE INDEX IF NOT EXISTS g11_attempt_connection ON g11_connection_attempts(connection_id)')
            c.execute('CREATE TABLE IF NOT EXISTS g11_connection_tests(connection_id TEXT NOT NULL,version INTEGER NOT NULL,result TEXT NOT NULL,tested_at TEXT NOT NULL,PRIMARY KEY(connection_id,version))')
            c.execute('CREATE TABLE IF NOT EXISTS g12_connection_test_operations(connection_id TEXT NOT NULL,operation_id TEXT NOT NULL,version INTEGER NOT NULL,config_hash TEXT NOT NULL,result TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(connection_id,operation_id))')
            # A lost caller or backend process never authorizes another HTTP call.
            # Only public identity/result is durable; no credential fingerprint.
            for row in c.execute('SELECT connection_id,operation_id,result FROM g12_connection_test_operations').fetchall():
                item = json.loads(row['result'])
                if item.get('status') == 'in_progress':
                    item.update(status='unknown', passed=False, code='test_interrupted', failure_stage='unknown',
                                error='上次进程在操作完成前退出，远端结果未知；相同操作不会重新发送',
                                http_sent=None, remote_request_count=None)
                    c.execute('UPDATE g12_connection_test_operations SET result=?,updated_at=? WHERE connection_id=? AND operation_id=?',
                              (dumps(item),now(),row['connection_id'],row['operation_id']))
            # A process crash cannot establish that a provider request was free.
            for row in c.execute("SELECT id,data FROM g11_connection_attempts WHERE json_extract(data,'$.ended_at') IS NULL").fetchall():
                item = json.loads(row['data'])
                if item.get('ended_at') is None:
                    item.update(result='interrupted',code='process_interrupted',ended_at=now(),
                                cost_status='unknown',amount=None,cost_reason='process_interrupted')
                    c.execute('UPDATE g11_connection_attempts SET data=? WHERE id=?',(dumps(item),row['id']))

    def _version(self, connection_id, version=None, *, allow_disabled=False):
        with self.store.lock:
            head = self.store.conn.execute('SELECT * FROM g11_connections WHERE id=?',(connection_id,)).fetchone()
            if head is None or head['deleted']:
                raise GatewayError('connection_missing','连接不存在或已删除；历史调用仍保留')
            if head['disabled'] and not allow_disabled:
                raise GatewayError('connection_disabled','连接已停用；请启用后再发送请求')
            number = version if version is not None else head['current_version']
            row = self.store.conn.execute('SELECT * FROM g11_connection_versions WHERE connection_id=? AND version=?',(connection_id,number)).fetchone()
            if row is None:
                raise GatewayError('connection_version_missing','连接版本不存在')
            return dict(head), dict(row), json.loads(row['config'])

    def _validate(self, settings):
        config = {**DEFAULTS, **{key:deepcopy(value) for key,value in settings.items() if key in PUBLIC_FIELDS}}
        config['name'] = str(config.get('name') or config.get('model') or '模型连接').strip()
        if type(config.get('max_calls')) is not int or config['max_calls'] <= 0:
            raise GatewayError('invalid_limits','请明确设置连接的正整数请求上限')
        if not config['name'] or len(config['name']) > 120:
            raise GatewayError('invalid_name','连接名称须为1—120字符')
        unknown = set(settings) - PUBLIC_FIELDS - SECRET_FIELDS
        if unknown:
            raise GatewayError('unsupported_parameter','不支持的连接参数：'+', '.join(sorted(unknown)))
        for field, low, high in (('concurrency',1,32),('max_tokens',1,16384),('context_chars',1000,100000)):
            if type(config[field]) is not int or not low <= config[field] <= high:
                raise GatewayError('invalid_limits',f'{field}须为{low}—{high}的整数')
        if config.get('owner_max_calls') is not None and (type(config['owner_max_calls']) is not int or config['owner_max_calls'] <= 0):
            raise GatewayError('invalid_limits','主体请求上限须为正整数')
        if type(config['strict_unknown']) is not bool or type(config['fake_gateway']) is not bool:
            raise GatewayError('invalid_connection','额度策略和假网关选项须为布尔值')
        if isinstance(config['temperature'],bool) or not isinstance(config['temperature'],(float,int)) or not math.isfinite(config['temperature']) or not 0<=config['temperature']<=2:
            raise GatewayError('invalid_connection','temperature须为0—2之间的有限数字')
        pricing = config.get('pricing') or {}
        if not isinstance(pricing,dict):
            raise GatewayError('invalid_price','计价设置须为对象')
        for key in ('input_per_million','output_per_million','cached_input_per_million'):
            if key in pricing:
                try: pricing[key] = str(_decimal(pricing[key]))
                except ValueError as exc: raise GatewayError('invalid_price',key+'须为非负有限金额') from exc
        for key in ('currency','version','source'):
            if key in pricing and (not isinstance(pricing[key],str) or len(pricing[key])>500):
                raise GatewayError('invalid_price','计价币种、版本和来源须为文本')
        config['pricing'] = pricing
        ephemeral = {key:deepcopy(settings[key]) for key in SECRET_FIELDS if key in settings}
        try:checked = Gateway({**config,**ephemeral},validate_only=True)
        except ValueError as exc:
            raise GatewayError('invalid_limits','金额上限须为非负有限十进制数值') from exc
        # User text cannot covertly copy a supplied credential to public metadata.
        clean = checked._clean(config)
        if clean != config:
            raise GatewayError('credential_in_public_config','非秘密配置中包含本次凭据，请移除后保存')
        # A later form may accidentally paste a previous in-memory secret into a
        # public field without re-supplying that secret in this request.
        encoded=dumps(config)
        for held in self.secrets.values():
            values=[held.get('api_key'),*(held.get('extra_headers') or {}).values()]
            if any(value and dumps(value)[1:-1] in encoded for value in values):
                raise GatewayError('credential_in_public_config','非秘密配置中包含本进程已有凭据，请移除后保存')
        return config, ephemeral

    def save(self, settings, id=None, *, inherit_credentials=False, source_version=None):
        with self.lock:
            if not isinstance(settings, dict) or type(inherit_credentials) is not bool:
                raise GatewayError('invalid_connection','连接参数须为对象，凭据沿用选择须为布尔值')
            old_config = {}
            if id is not None:
                head,row,old_config = self._version(id,allow_disabled=True)
            config,secrets = self._validate({**old_config,**settings})
            if inherit_credentials:
                if id is None or type(source_version) is not int:
                    raise GatewayError('credential_source_required','沿用凭据须明确选择同一连接的来源版本')
                _,source_row,source_config = self._version(id, source_version, allow_disabled=True)
                if any(config[field] != source_config[field] for field in TARGET_FIELDS):
                    raise GatewayError('credential_target_changed','协议、服务地址、模型或鉴权目标改变时须重新提供凭据，不能沿用旧目标秘密')
                source_key = (id,source_row['version'])
                if source_key not in self.secrets:
                    raise GatewayError('credentials_required','来源版本本进程没有凭据；请重新输入')
                if any(field in settings for field in SECRET_FIELDS):
                    raise GatewayError('ambiguous_credentials','沿用凭据与重新提供凭据只能明确选择一种')
                secrets = deepcopy(self.secrets[source_key])
                self._validate({**config,**secrets})
            connection_id = id or uuid4().hex
            with self.store.transaction() as c:
                if id is None:
                    version = 1
                    c.execute('INSERT INTO g11_connections VALUES(?,?,0,0,?)',(connection_id,version,now()))
                else:
                    version = head['current_version']+1
                    c.execute('UPDATE g11_connections SET current_version=? WHERE id=?',(version,connection_id))
                c.execute('INSERT INTO g11_connection_versions VALUES(?,?,?,?,?)',(connection_id,version,dumps(config),digest(config),now()))
            self.secrets[(connection_id,version)] = secrets
            self.credential_epochs[(connection_id,version)] = uuid4().hex
            return self.get(connection_id)

    def credentials(self, connection_id, settings, version=None):
        """Compatibility adapter: blank legacy inputs preserve existing secrets."""
        if not isinstance(settings,dict) or set(settings)-SECRET_FIELDS:
            raise GatewayError('invalid_credentials','凭据操作只能提供 Key、额外请求头与真实调用启用')
        with self.lock:
            _,row,_ = self._version(connection_id,version)
            old = self.secrets.get((connection_id,row['version']),{})
            actions = {field: {'action':'update','value':settings[field]} if settings.get(field) else {'action':'keep'}
                       for field in ('api_key','extra_headers')}
            actions['live_enabled'] = settings.get('live_enabled',old.get('live_enabled',False))
            return self.credentials_actions(connection_id,actions,row['version'])

    def _apply_credentials(self, connection_id, version, config, actions):
        if not isinstance(actions,dict) or set(actions)-{'api_key','extra_headers','live_enabled'}:
            raise GatewayError('invalid_credentials','凭据动作只允许 Key、额外请求头及明确启用选择')
        if type(actions.get('live_enabled')) is not bool:
            raise GatewayError('activation_required','请明确选择是否启用本版本的真实调用')
        key=(connection_id,version)
        previous=self.secrets.get(key,{})
        secrets=deepcopy(previous)
        for field in ('api_key','extra_headers'):
            action=actions.get(field)
            if not isinstance(action,dict) or action.get('action') not in ('keep','update','clear') or set(action)-{'action','value'}:
                raise GatewayError('invalid_credentials',field+'须选择 keep、update 或 clear')
            kind=action['action']
            if kind != 'update' and 'value' in action:
                raise GatewayError('invalid_credentials',field+'保留或清除动作不能附带秘密值')
            if kind == 'clear':secrets.pop(field,None)
            elif kind == 'update':
                value=action.get('value')
                if (field=='api_key' and (not isinstance(value,str) or not value.strip())) or (field=='extra_headers' and (not isinstance(value,dict) or not value)):
                    raise GatewayError('invalid_credentials',field+'更新值不能为空；清除请选择 clear')
                secrets[field]=deepcopy(value)
        secrets['live_enabled']=actions['live_enabled']
        _,secrets=self._validate({**config,**secrets})
        # No-op keep does not invalidate a test for the same actual credentials.
        if key not in self.secrets or secrets != previous:
            self.secrets[key]=secrets
            self.credential_epochs[key]=uuid4().hex
            self.instances.pop(key,None)
        return self.credential_epochs[key]

    def credentials_actions(self, connection_id, actions, version):
        """Apply independent keep/update/clear actions to one exact public version."""
        if type(version) is not int:
            raise GatewayError('connection_version_required','凭据操作须明确选择连接版本')
        with self.lock:
            _,row,config = self._version(connection_id,version)
            key=(connection_id,row['version'])
            self._apply_credentials(connection_id,row['version'],config,actions)
            return self.get(connection_id,row['version'])

    def get(self, connection_id, version=None):
        with self.lock:
            return self._get(connection_id,version)

    def _get(self, connection_id, version=None):
        head,row,config = self._version(connection_id,version,allow_disabled=True)
        key=(connection_id,row['version'])
        ephemeral=self.secrets.get(key,{})
        ready=key in self.secrets and (config['fake_gateway'] or (ephemeral.get('live_enabled') is True and
                (config['auth_mode']=='local_none' or bool(ephemeral.get('api_key')))))
        summary=self.summary(connection_id)
        with self.store.lock:
            test=self.store.conn.execute('SELECT result,tested_at FROM g11_connection_tests WHERE connection_id=? AND version=?',key).fetchone()
        status='credentials_required' if not ready else 'configuration_checked'
        if test and ready and json.loads(test['result']).get('credential_epoch') == self.credential_epochs.get(key):
            status='test_passed' if json.loads(test['result'])['passed'] else 'test_failed'
        if summary['attempts']>=config['max_calls']:status='quota_exhausted'
        if config['strict_unknown'] and summary['unknown_attempts']:status='cost_unknown'
        if config.get('max_cost') is not None:
            currency=config['pricing'].get('currency')
            if not currency or summary['unknown_attempts'] or set(summary['currencies'])-{currency}:
                status='cost_unknown'
            elif sum((Decimal(value) for value in summary['currencies'].get(currency,{}).values()),Decimal(0))>=Decimal(str(config['max_cost'])):
                status='cost_exhausted'
        if head['disabled']:status='disabled'
        return {**config,'connection_id':connection_id,'connection_version':row['version'],
                'config_hash':row['config_hash'],'created_at':row['created_at'],
                'status':status,'ready':bool(ready and status not in ('disabled','quota_exhausted','cost_unknown','cost_exhausted')),
                'disabled':bool(head['disabled']),'credentials':'memory_only',
                'api_key_present':bool(ephemeral.get('api_key')),
                'extra_headers_present':bool(ephemeral.get('extra_headers')),
                'live_enabled':ephemeral.get('live_enabled') is True,
                'credential_epoch':self.credential_epochs.get(key),
                'endpoint':config['base_url'].rstrip('/')+'/chat/completions',
                'remaining_calls':max(0,config['max_calls']-summary['attempts']), 'cost_summary':summary,
                'last_test':{**json.loads(test['result']),'tested_at':test['tested_at']} if test else None}

    def list(self):
        with self.store.lock:
            ids=[r[0] for r in self.store.conn.execute('SELECT id FROM g11_connections WHERE deleted=0 ORDER BY created_at,id')]
        return [self.get(id) for id in ids]

    def copy(self, id):
        _,_,config=self._version(id,allow_disabled=True)
        config['name']+=' 副本'
        return self.save(config)

    def disable(self, id, disabled=True):
        self._version(id,allow_disabled=True)
        with self.store.transaction() as c:
            c.execute('UPDATE g11_connections SET disabled=? WHERE id=?',(int(disabled),id))
        return self.get(id)

    def delete(self, id):
        self._version(id,allow_disabled=True)
        with self.store.transaction() as c:
            if c.execute('SELECT 1 FROM g11_bindings WHERE connection_id=? LIMIT 1',(id,)).fetchone():
                raise Conflict('connection_in_use: 此连接已绑定场次；请停用，历史引用必须保留')
            for row in c.execute('SELECT data FROM v2_intakes'):
                draft=json.loads(row[0])
                bindings=[draft.get('connection_binding'),draft.get('model_binding')]
                for change in draft.get('connection_binding_history',[]):
                    if isinstance(change,dict):bindings.extend((change.get('previous'),change.get('binding')))
                if any(isinstance(binding,dict) and binding.get('connection_id')==id for binding in bindings):
                    raise Conflict('connection_in_use: 此连接被访谈当前或历史版本引用；请停用，历史引用必须保留')
            c.execute('UPDATE g11_connections SET deleted=1,disabled=1 WHERE id=?',(id,))
        for key in list(self.secrets):
            if key[0]==id:self.secrets.pop(key,None)
        return {'connection_id':id,'deleted':True,'history_preserved':True}

    def gateway(self, id, version=None):
        with self.lock:
            _,row,config=self._version(id,version)
            key=(id,row['version'])
            if key not in self.secrets:
                raise GatewayError('credentials_required','重启后须显式重新提供凭据或确认本机假网关；不会自动调用')
            if key not in self.instances:
                self.credential_epochs.setdefault(key,uuid4().hex)
                settings={**config,**self.secrets.get(key,{}),'connection_id':id,'connection_version':row['version'],
                          'credential_epoch':self.credential_epochs[key]}
                self.instances[key]=ManagedGateway(self,Gateway(settings),id,row['version'])
            return self.instances[key]

    def bind(self, sid, aid, id, version=None):
        _,row,config=self._version(id,version)
        with self.store.transaction() as c:
            snap=self.store.get(sid)
            if snap['status'] not in ('created','paused','interrupted','failed'):
                raise Conflict('connection_binding_requires_boundary')
            if aid not in snap['state']['accounts']:
                raise ValueError('unknown_agent')
            before=c.execute('SELECT connection_id,version FROM g11_bindings WHERE session_id=? AND agent_id=?',(sid,aid)).fetchone()
            c.execute('INSERT INTO g11_bindings VALUES(?,?,?,?,?) ON CONFLICT(session_id,agent_id) DO UPDATE SET connection_id=excluded.connection_id,version=excluded.version,updated_at=excluded.updated_at',
                      (sid,aid,id,row['version'],now()))
        return {'session_id':sid,'agent_id':aid,'connection_id':id,'connection_version':row['version'],
                'config_hash':row['config_hash'],'model':config['model'],'protocol':config['protocol'],
                'pricing':deepcopy(config['pricing']),'previous':dict(before) if before else None,
                'mixed_configuration':bool(before and (before['connection_id'],before['version'])!=(id,row['version'])),
                'recovery_mode':'rebuilt_from_committed_window','credentials':'memory_only','auto_started':False}

    def resolve(self, sid, aid, default=None):
        with self.store.lock:
            row=self.store.conn.execute('SELECT connection_id,version FROM g11_bindings WHERE session_id=? AND agent_id=?',(sid,aid)).fetchone()
        if row:return self.gateway(row['connection_id'],row['version'])
        if isinstance(default,dict):return self.gateway(default['connection_id'],default.get('connection_version'))
        if default:return self.gateway(default)
        return None

    def calls(self, id):
        with self.store.lock:
            return [json.loads(r[0]) for r in self.store.conn.execute('SELECT data FROM g11_connection_attempts WHERE connection_id=? ORDER BY rowid',(id,))]

    def summary(self, id):
        # Do not load model contexts to render a connection card. Stream only
        # compact fee columns and retain exact Decimal sums, never SQLite floats.
        currencies={};owners={};count=unknown=0
        with self.store.lock:
            rows=self.store.conn.execute("SELECT owner_kind,owner_id,json_extract(data,'$.cost_status'),json_extract(data,'$.amount'),json_extract(data,'$.currency') FROM g11_connection_attempts WHERE connection_id=?",(id,))
            for kind,owner_id,status,amount,currency in rows:
                count+=1
                owner=owners.setdefault(f'{kind}:{owner_id}',{'attempts':0,'unknown':0});owner['attempts']+=1
                if status not in ('confirmed','estimated') or amount is None:
                    unknown+=1;owner['unknown']+=1
                else:
                    currency=currency or 'unknown'
                    totals=currencies.setdefault(currency,{'confirmed':Decimal(0),'estimated':Decimal(0)})
                    totals[status]+=Decimal(amount)
        return {'attempts':count,'unknown_attempts':unknown,'known_attempts':count-unknown,
                'coverage':'no_calls' if not count else ('partial' if unknown else 'complete'),
                'currencies':{currency:{k:str(v) for k,v in sums.items()} for currency,sums in currencies.items()},
                'owners':owners,'zero_calls_amount':'0' if not count else None}

    def page(self, id, after=0, limit=200):
        after=max(0,int(after));limit=max(1,min(500,int(limit)))
        with self.store.lock:
            rows=self.store.conn.execute('SELECT data FROM g11_connection_attempts WHERE connection_id=? ORDER BY rowid LIMIT ? OFFSET ?',(id,limit+1,after)).fetchall()
        return {'attempts':[json.loads(r[0]) for r in rows[:limit]],'next_cursor':after+min(len(rows),limit),
                'has_more':len(rows)>limit,'summary':self.summary(id)}

    def _reserve(self, id, version, record, upstream):
        # The caller's run reservation uses a nested SAVEPOINT; both counters and
        # started records commit or roll back together under the store RLock.
        with self.store.transaction() as c:
            _,_,config=self._version(id,version)
            count=c.execute('SELECT count(*) FROM g11_connection_attempts WHERE connection_id=?',(id,)).fetchone()[0]
            if count>=config['max_calls']:
                raise GatewayError('connection_call_limit','连接总请求上限已用尽；失败尝试也占次数')
            owner_limit=config.get('owner_max_calls')
            if owner_limit is not None and c.execute('SELECT count(*) FROM g11_connection_attempts WHERE connection_id=? AND owner_kind=? AND owner_id=?',(id,record['owner_kind'],record['owner_id'])).fetchone()[0]>=owner_limit:
                raise GatewayError('connection_owner_limit','此连接的主体请求上限已用尽')
            uncertain=c.execute("SELECT 1 FROM g11_connection_attempts WHERE connection_id=? AND (json_extract(data,'$.ended_at') IS NULL OR coalesce(json_extract(data,'$.cost_status'),'unknown') NOT IN ('estimated','confirmed') OR json_extract(data,'$.amount') IS NULL) LIMIT 1",(id,)).fetchone()
            if config['strict_unknown'] and uncertain:
                raise GatewayError('connection_cost_unknown','严格额度策略：有未知费用或在途请求，暂停后续调用')
            if config.get('max_cost') is not None:
                currency=config['pricing'].get('currency')
                rows=c.execute("SELECT json_extract(data,'$.ended_at'),json_extract(data,'$.amount'),json_extract(data,'$.currency') FROM g11_connection_attempts WHERE connection_id=?",(id,)).fetchall()
                if not currency or any(not end or amount is None or unit!=currency for end,amount,unit in rows):
                    raise GatewayError('connection_cost_unknown','金额阈值缺少同币种完整费用依据，暂停后续请求')
                if sum((Decimal(amount) for end,amount,unit in rows if amount is not None and unit==currency),Decimal(0))>=Decimal(str(config['max_cost'])):
                    raise GatewayError('connection_cost_limit','已达到连接已知金额阈值；这不是服务商账单绝对封顶')
            if upstream:upstream(deepcopy(record))
            c.execute('INSERT INTO g11_connection_attempts VALUES(?,?,?,?,?,?)',(record['call_attempt_id'],id,version,record['owner_kind'],record['owner_id'],dumps(record)))

    def _record(self, id, version, record, upstream):
        with self.store.transaction() as c:
            c.execute('UPDATE g11_connection_attempts SET data=? WHERE id=?',(dumps(record),record['call_attempt_id']))
            if upstream:upstream(deepcopy(record))

    @staticmethod
    def _stage(code, attempts):
        if not attempts:return 'preflight'
        last=attempts[-1]
        if last.get('http_status') in (401,403):return 'authentication'
        if last.get('http_status') is not None and not 200 <= last['http_status'] < 300:return 'http'
        if code == 'parse_error':return last.get('failure_stage','action_format')
        if code in ('request_timeout','transport_error','response_too_large','cancelled'):return 'transport'
        return 'action_format'

    def _test_request(self, gateway, epoch, cancel=None, operation_id=None):
        """Use the immutable gateway/epoch captured together before releasing lock."""
        def record_attempt(row):
            self.store.record_call(None,row)
            if operation_id:
                with self.store.transaction() as c:
                    saved=c.execute('SELECT result FROM g12_connection_test_operations WHERE connection_id=? AND operation_id=?',
                                    (gateway.id,operation_id)).fetchone()
                    if saved:
                        item=json.loads(saved[0])
                        item.update(attempt_ids=[row['call_attempt_id']],remote_request_count=0 if row.get('http_sent') is False else 1,
                                    http_sent=row.get('http_sent'),http_status=row.get('http_status'))
                        c.execute('UPDATE g12_connection_test_operations SET result=?,updated_at=? WHERE connection_id=? AND operation_id=?',
                                  (dumps(item),now(),gateway.id,operation_id))
        try:
            def parse(text):
                from nego_v2.model_gateway import parse_json
                result=parse_json(text)
                if result.get('action')!='pass':raise ValueError('测试须返回 pass 动作')
                return result
            result,meta=gateway.request([{'role':'system','content':'Return one JSON object only: {"action":"pass","reason":"connection test"}.'},
                                        {'role':'user','content':'Minimal connection test. No enterprise data is included.'}],
                owner_kind='connection_test',owner_id=gateway.id,retries=0,parse=parse,cancel=cancel,
                max_tokens=min(gateway.config.get('max_tokens',2048),256),
                on_attempt=record_attempt)
            attempts=meta['attempts']
            outcome={'passed':True,'code':None,'action':result['action'],
                     'failure_stage':None,
                     'usage_present':meta['usage']['input_tokens'] is not None and meta['usage']['output_tokens'] is not None,
                     'usage':meta['usage'],'costs':meta['costs'],
                     'coverage':'仅验证本次HTTP、模型响应和JSON动作；不保证其他任务表现'}
        except GatewayError as exc:
            attempts=exc.attempts
            outcome={'passed':False,'code':exc.code,'error':str(exc),'failure_stage':self._stage(exc.code,attempts),
                     'coverage':'本次连接测试失败；未开始协商'}
        outcome.update(status='completed',credential_epoch=epoch,connection_id=gateway.id,
                       connection_version=gateway.version,endpoint=gateway.config['base_url'].rstrip('/')+'/chat/completions',
                       attempt_ids=[r['call_attempt_id'] for r in attempts],
                       remote_request_count=sum(r.get('http_sent') is not False for r in attempts),
                       http_sent=attempts[-1].get('http_sent') if attempts else False,
                       http_status=attempts[-1].get('http_status') if attempts else None,
                       preflight=[{'check':'configuration_credentials_budget','passed':bool(attempts),
                                   'code':outcome['code'] if not attempts else None}])
        return outcome

    def _remember_test(self,id,version,outcome):
        with self.lock:
            with self.store.transaction() as c:
                current=self.credential_epochs.get((id,version))
                previous=c.execute('SELECT result FROM g11_connection_tests WHERE connection_id=? AND version=?',(id,version)).fetchone()
                # A slow old-generation response cannot displace a completed
                # current-generation test. Its own operation history remains.
                if previous and outcome.get('credential_epoch')!=current and json.loads(previous[0]).get('credential_epoch')==current:
                    return
                c.execute('INSERT INTO g11_connection_tests VALUES(?,?,?,?) ON CONFLICT(connection_id,version) DO UPDATE SET result=excluded.result,tested_at=excluded.tested_at',
                          (id,version,dumps(outcome),now()))

    def test(self, id, version=None, cancel=None):
        """Legacy explicit test; the current UI uses durable apply_and_test instead."""
        with self.lock:
            _,row,config=self._version(id,version,allow_disabled=True)
            version=row['version'];epoch=self.credential_epochs.get((id,version))
            try:gateway=self.gateway(id,version)
            except GatewayError as exc:
                outcome={'passed':False,'code':exc.code,'error':str(exc),'failure_stage':'preflight',
                         'status':'completed','connection_id':id,'connection_version':version,'credential_epoch':epoch,
                         'endpoint':config['base_url'].rstrip('/')+'/chat/completions','attempt_ids':[],
                         'remote_request_count':0,'http_sent':False,'http_status':None,
                         'preflight':[{'check':'configuration_credentials','passed':False,'code':exc.code}]}
                self._remember_test(id,version,outcome)
                return {**outcome,'connection':self.get(id,version)}
        outcome=self._test_request(gateway,epoch,cancel)
        self._remember_test(id,version,outcome)
        return {**outcome,'connection':self.get(id,version)}

    def apply_and_test(self,id,version,*,operation_id,config_hash,credential_actions,public_settings=None,cancel=None):
        """Apply this form's credentials, bind their epoch, and send at most once.

        The durable operation identity is reserved before network work; retries of
        that identity only inspect a result. A pending operation from a previous
        process becomes unknown instead of being replayed over HTTP.
        """
        if not isinstance(operation_id,str) or not re.fullmatch(r'[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',operation_id):
            raise GatewayError('invalid_operation_id','测试操作ID须为一次生成的UUID；结果未知时应继续查询相同ID')
        if type(version) is not int:
            raise GatewayError('connection_version_required','测试须明确指定已保存连接版本')
        operation_id=operation_id.lower()
        with self.lock:
            _,row,config=self._version(id,version,allow_disabled=True)
            with self.store.lock:
                saved=self.store.conn.execute('SELECT version,result FROM g12_connection_test_operations WHERE connection_id=? AND operation_id=?',(id,operation_id)).fetchone()
            if saved:
                if saved['version'] != version:
                    raise GatewayError('operation_version_mismatch','同一测试操作不能换绑连接版本')
                return {**json.loads(saved['result']),'deduplicated':True,'connection':self.get(id,version)}
            # Even an apparently valid UUID must not become a credential store
            # if a caller mistakenly pastes a Key into the operation-id field.
            secret_values=[]
            for held in self.secrets.values():
                secret_values.extend([held.get('api_key'),*(held.get('extra_headers') or {}).values()])
            if isinstance(credential_actions,dict):
                key_action=credential_actions.get('api_key')
                headers_action=credential_actions.get('extra_headers')
                if isinstance(key_action,dict):secret_values.append(key_action.get('value'))
                if isinstance(headers_action,dict) and isinstance(headers_action.get('value'),dict):
                    secret_values.extend(headers_action['value'].values())
            if any(isinstance(secret,str) and secret and secret.lower() in operation_id for secret in secret_values):
                raise GatewayError('credential_in_operation_id','测试操作标识不能包含凭据；请使用独立生成的UUID')
            outcome={'passed':False,'code':None,'status':'in_progress','failure_stage':None,
                     'operation_id':operation_id,'connection_id':id,'connection_version':version,
                     'config_hash':row['config_hash'],'credential_epoch':self.credential_epochs.get((id,version)),
                     'endpoint':config['base_url'].rstrip('/')+'/chat/completions',
                     'attempt_ids':[],'remote_request_count':0,'http_sent':False,'http_status':None,'preflight':[]}
            try:
                self._version(id,version)
                if config_hash != row['config_hash']:
                    raise GatewayError('configuration_changed','表单配置身份与所选保存版本不一致，请重新载入或保存')
                if public_settings is not None:
                    if not isinstance(public_settings,dict) or set(public_settings)-PUBLIC_FIELDS:
                        raise GatewayError('invalid_public_settings','公开配置预检只接受已定义的公开字段')
                    checked,_=self._validate({**config,**public_settings})
                    differences=[field for field in sorted(PUBLIC_FIELDS) if checked.get(field)!=config.get(field)]
                    if differences:
                        outcome['changed_fields']=differences
                        raise GatewayError('unsaved_public_config','有未保存公开配置：'+', '.join(differences))
                outcome['preflight'].append({'check':'saved_public_config','passed':True})
                with self.store.lock:
                    active=self.store.conn.execute("SELECT operation_id FROM g12_connection_test_operations WHERE connection_id=? AND version=? AND json_extract(result,'$.status')='in_progress' LIMIT 1",(id,version)).fetchone()
                if active:
                    outcome['active_operation_id']=active['operation_id']
                    raise GatewayError('test_in_progress','此连接版本已有测试在途；查询原操作，不重复发送')
                epoch=self._apply_credentials(id,version,config,credential_actions)
                outcome['credential_epoch']=epoch
                secrets=self.secrets[(id,version)]
                if not config['fake_gateway']:
                    if not secrets.get('live_enabled'):
                        raise GatewayError('live_disabled','尚未明确启用此版本的真实调用，0次远端请求')
                    if config['auth_mode']=='api_key' and not secrets.get('api_key'):
                        raise GatewayError('api_key_required','此版本尚无API Key，请更新本次凭据，0次远端请求')
                outcome['preflight'].append({'check':'current_credentials_activation','passed':True})
                gateway=self.gateway(id,version)
            except GatewayError as exc:
                outcome.update(status='completed',code=exc.code,error=str(exc),failure_stage='preflight')
                outcome['preflight'].append({'check':'configuration_credentials','passed':False,'code':exc.code})
            with self.store.transaction() as c:
                c.execute('INSERT INTO g12_connection_test_operations VALUES(?,?,?,?,?,?)',
                          (id,operation_id,version,row['config_hash'],dumps(outcome),now()))
            if outcome['status']=='completed':
                self._remember_test(id,version,outcome)
                return {**outcome,'connection':self.get(id,version)}
        completed=self._test_request(gateway,epoch,cancel,operation_id)
        completed={**outcome,**completed,'operation_id':operation_id,
                   'preflight':outcome['preflight']+completed['preflight']}
        with self.store.transaction() as c:
            c.execute('UPDATE g12_connection_test_operations SET result=?,updated_at=? WHERE connection_id=? AND operation_id=?',
                      (dumps(completed),now(),id,operation_id))
        self._remember_test(id,version,completed)
        return {**completed,'connection':self.get(id,version)}


class ManagedGateway:
    def __init__(self, registry, delegate, id, version):
        self.registry,self.delegate,self.id,self.version=registry,delegate,id,version

    def __getattr__(self, name):
        return getattr(self.delegate,name)

    def public_config(self):
        return self.delegate.public_config()

    @contextmanager
    def _slot(self, cancel):
        # Versions share one connection counter. While old-version requests are
        # in flight, their smaller concurrency ceiling remains respected.
        limit=self.delegate.config['concurrency']
        token=uuid4().hex
        with self.registry.slot_condition:
            active=self.registry.slots.setdefault(self.id,{})
            while len(active)>=min([limit,*active.values()]):
                if cancel is not None and cancel.is_set():raise GatewayError('cancelled','等待连接并发槽时已取消')
                self.registry.slot_condition.wait(0.05)
            active[token]=limit
        try:yield
        finally:
            with self.registry.slot_condition:
                self.registry.slots[self.id].pop(token,None)
                self.registry.slot_condition.notify_all()

    def request(self, messages, **kwargs):
        callback=kwargs.pop('on_attempt',None)
        reserve=kwargs.pop('reserve_attempt',None)
        cancel=kwargs.get('cancel')
        def reserve_if_active(row):
            if cancel is not None and cancel.is_set():
                raise GatewayError('cancelled','请求在额度预留前已取消')
            if reserve:reserve(row)
            # This callback is inside _reserve's transaction, so an upstream
            # cancellation rolls back both connection and run reservations.
            if cancel is not None and cancel.is_set():
                raise GatewayError('cancelled','请求在额度预留期间已取消，未发送HTTP')
        with self._slot(kwargs.get('cancel')):
            return self.delegate.request(messages,
                reserve_attempt=lambda row:self.registry._reserve(self.id,self.version,row,reserve_if_active),
                on_attempt=lambda row:self.registry._record(self.id,self.version,row,callback),**kwargs)
