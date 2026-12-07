"""Single-owner SQLite event store. Candidate cycles and metric samples commit together."""
from contextlib import contextmanager, closing
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from nego_v2.evaluation import initial_state, metrics, METRICS_VERSION
from nego_v2.runtime_paths import RuntimePaths


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


class Conflict(ValueError):
    code = 'state_conflict'


class Store:
    def __init__(self, path, paths=None):
        self.paths = paths or RuntimePaths.create()
        self.path = self.paths.checked(path)
        self.paths.directory(self.path.parent)
        self.lock = threading.RLock()
        self.owner = open(str(self.path) + '.owner', 'a+b')
        try:
            self.owner.seek(0)
            if os.name == 'nt':
                import msvcrt
                if self.owner.read(1) == b'':
                    self.owner.write(b'0')
                    self.owner.flush()
                self.owner.seek(0)
                msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.owner.close()
            raise Conflict('database_busy: 已有进程持有该数据库写入权') from None
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys=ON')
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA synchronous=FULL')
        self.fault = None
        try:
            self._migrate()
        except BaseException:
            self.conn.close()
            self.owner.close()
            raise
        with self.transaction() as c:
            for row in c.execute("SELECT id,state FROM v2_sessions WHERE status IN ('running','pause_requested','stopping')").fetchall():
                state = json.loads(row['state'])
                state['generation'] += 1
                c.execute("UPDATE v2_sessions SET status='interrupted',reason='process_restart',state=?,updated_at=? WHERE id=?",
                          (dumps(state), now(), row['id']))
                self._append(c, row['id'], dict(type='interrupted', cycle=state['cycle'], state_version=state['state_version'],
                                              generation=state['generation'], payload={'reason': 'process_restart', 'recovery': 'committed_boundary'}, visibility='public'))
            # Started remote attempts cannot be assumed free after process loss.
            for row in c.execute('SELECT id,data FROM v2_calls').fetchall():
                item = json.loads(row['data'])
                if item.get('status') in ('started', 'requesting') or not item.get('ended_at'):
                    item.update(status='interrupted', result='interrupted', code='process_interrupted', cost_status='unknown', amount=None, cost_reason='process_interrupted', ended_at=now())
                    c.execute('UPDATE v2_calls SET data=? WHERE id=?', (dumps(item), row['id']))

    def _migrate(self):
        relations_missing = self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_relations'").fetchone() is None
        version = self.conn.execute('PRAGMA user_version').fetchone()[0]
        if version > 4:
            raise Conflict('database_newer_than_application')
        existing = self.conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        if existing and version < 3:
            target = self.paths.checked(self.path.parent / ('backup-before-v3-' + uuid4().hex + '.db'))
            with closing(sqlite3.connect(target)) as backup:
                self.conn.backup(backup)
        self.conn.executescript('''
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS v2_sessions(id TEXT PRIMARY KEY, config TEXT NOT NULL, state TEXT NOT NULL,
          status TEXT NOT NULL, reason TEXT, last_seq INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS v2_events(session_id TEXT NOT NULL REFERENCES v2_sessions(id), seq INTEGER NOT NULL,
          cycle INTEGER NOT NULL, type TEXT NOT NULL, negotiation_id TEXT, offer_id TEXT, data TEXT NOT NULL,
          PRIMARY KEY(session_id,seq));
        CREATE INDEX IF NOT EXISTS v2_chain ON v2_events(session_id,negotiation_id,seq);
        CREATE INDEX IF NOT EXISTS v2_offer_events ON v2_events(session_id,offer_id,seq);
        CREATE INDEX IF NOT EXISTS v2_event_type ON v2_events(session_id,type,seq);
        CREATE TABLE IF NOT EXISTS v2_relations(session_id TEXT NOT NULL,agent_id TEXT NOT NULL,seq INTEGER NOT NULL,
          PRIMARY KEY(session_id,agent_id,seq));
        CREATE TABLE IF NOT EXISTS v2_samples(session_id TEXT NOT NULL,agent_id TEXT NOT NULL,seq INTEGER NOT NULL,
          cycle INTEGER NOT NULL,kind TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(session_id,agent_id,seq));
        CREATE INDEX IF NOT EXISTS v2_samples_cycle ON v2_samples(session_id,agent_id,cycle,seq);
        CREATE TABLE IF NOT EXISTS v2_boundaries(session_id TEXT NOT NULL,seq INTEGER NOT NULL,state TEXT NOT NULL,
          PRIMARY KEY(session_id,seq));
        CREATE TABLE IF NOT EXISTS v2_commands(session_id TEXT NOT NULL,id TEXT NOT NULL,hash TEXT NOT NULL,result TEXT NOT NULL,
          PRIMARY KEY(session_id,id));
        CREATE TABLE IF NOT EXISTS v2_actions(session_id TEXT NOT NULL,id TEXT NOT NULL,hash TEXT NOT NULL,actor TEXT NOT NULL,
          cycle INTEGER NOT NULL,generation INTEGER NOT NULL,data TEXT NOT NULL,committed INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(session_id,id));
        CREATE TABLE IF NOT EXISTS v2_calls(id TEXT PRIMARY KEY,session_id TEXT,owner_kind TEXT,owner_id TEXT,data TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS v2_calls_session ON v2_calls(session_id);
        CREATE TABLE IF NOT EXISTS v2_intakes(id TEXT PRIMARY KEY,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS v2_imports(id TEXT PRIMARY KEY,format TEXT NOT NULL,sha256 TEXT NOT NULL,raw TEXT NOT NULL,config_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS v2_create_requests(id TEXT PRIMARY KEY,hash TEXT NOT NULL,session_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS v2_runtime(session_id TEXT PRIMARY KEY,active_seconds REAL NOT NULL DEFAULT 0);
        COMMIT;
        ''')
        self.conn.execute('PRAGMA user_version='+str(max(3,version)))
        if relations_missing:
            with self.transaction() as c:
                for field in ('buyer_id','seller_id'):
                    c.execute(f"INSERT OR IGNORE INTO v2_relations SELECT session_id,json_extract(data,'$.payload.{field}'),seq FROM v2_events WHERE type IN ('offer','counter','trade') AND json_extract(data,'$.payload.{field}') IS NOT NULL")

    @contextmanager
    def transaction(self):
        with self.lock:
            nested = self.conn.in_transaction
            savepoint = 'nested_' + uuid4().hex
            self.conn.execute('SAVEPOINT '+savepoint if nested else 'BEGIN IMMEDIATE')
            try:
                yield self.conn
                self.conn.execute('RELEASE SAVEPOINT '+savepoint if nested else 'COMMIT')
            except BaseException:
                if self.conn.in_transaction:
                    if nested:
                        self.conn.execute('ROLLBACK TO SAVEPOINT '+savepoint)
                        self.conn.execute('RELEASE SAVEPOINT '+savepoint)
                    else:
                        self.conn.execute('ROLLBACK')
                raise

    def _append(self, c, sid, event):
        row = c.execute('SELECT last_seq FROM v2_sessions WHERE id=?', (sid,)).fetchone()
        seq = row[0] + 1
        event = deepcopy(event)
        event.update(event_schema_version='2', session_id=sid, seq=seq, event_id=f'{sid}:{seq}', timestamp=event.get('timestamp', now()))
        for key in ('action_id', 'command_id', 'offer_id', 'cycle_attempt_id', 'actor_id'):
            event.setdefault(key, None)
        event.setdefault('visibility', 'public')
        p = event.get('payload', {})
        c.execute('INSERT INTO v2_events VALUES(?,?,?,?,?,?,?)',
                  (sid, seq, event['cycle'], event['type'], p.get('negotiation_id'), event.get('offer_id'), dumps(event)))
        c.execute('UPDATE v2_sessions SET last_seq=?,updated_at=? WHERE id=?', (seq, now(), sid))
        if event['type'] in ('offer','counter','trade'):
            for aid in {p.get('buyer_id'),p.get('seller_id')} - {None}:
                c.execute('INSERT INTO v2_relations VALUES(?,?,?)',(sid,aid,seq))
        return event

    def _samples(self, c, sid, config, state, seq, timestamp, kind, rows=None):
        rows = rows if rows is not None else metrics(config, state)['agents']
        for aid, row in rows.items():
            point = dict(row, session_id=sid, cycle=state['cycle'], sample_kind=kind, event_seq=seq,
                         cursor=seq, state_version=state['state_version'], timestamp=timestamp)
            c.execute('INSERT INTO v2_samples VALUES(?,?,?,?,?,?)', (sid, aid, seq, state['cycle'], kind, dumps(point)))

    def ensure_model_schema(self,config):
        with self.lock:
            if config.get('model_version')=='electricity_single_slot_v1' and self.conn.execute('PRAGMA user_version').fetchone()[0]<4:
                if self.conn.in_transaction:
                    raise Conflict('energy_schema_upgrade_requires_top_level_create')
                target=self.paths.checked(self.path.parent / ('backup-before-energy-v4-'+uuid4().hex+'.db'))
                with closing(sqlite3.connect(target)) as backup:self.conn.backup(backup)
                # rc2 refuses versions above3 before reading/interpreting any
                # electricity ledger. Backups remain readable by the old app.
                self.conn.execute('PRAGMA user_version=4')

    def create(self, config, request_id=None):
        sid, state = uuid4().hex, initial_state(config)
        self.ensure_model_schema(config)
        with self.transaction() as c:
            if request_id is not None:
                if not isinstance(request_id,str) or not 1<=len(request_id)<=160:
                    raise ValueError('invalid_request_id')
                previous=c.execute('SELECT hash,session_id FROM v2_create_requests WHERE id=?',(request_id,)).fetchone()
                if previous:
                    if previous['hash']!=digest(config):raise Conflict('request_id_reused')
                    return self.get(previous['session_id'])
            c.execute('INSERT INTO v2_sessions VALUES(?,?,?,?,?,?,?,?)', (sid, dumps(config), dumps(state), 'created', None, 0, now(), now()))
            event = self._append(c, sid, dict(type='initial', cycle=0, state_version=0,generation=0,
                                            payload={'config_hash': config['config_hash']}, visibility='public'))
            c.execute('INSERT INTO v2_boundaries VALUES(?,?,?)', (sid,event['seq'],dumps(state)))
            self._samples(c,sid,config,state,event['seq'],event['timestamp'],'initial')
            if request_id is not None:
                c.execute('INSERT INTO v2_create_requests VALUES(?,?,?)',(request_id,digest(config),sid))
        return self.get(sid)

    def get(self, sid, at_seq=None):
        with self.lock:
            row = self.conn.execute('SELECT * FROM v2_sessions WHERE id=?', (sid,)).fetchone()
            if row is None:
                raise KeyError(sid)
            result = dict(row)
            result['config'], result['state'] = json.loads(row['config']), json.loads(row['state'])
            result['latest_cycle'] = result['state']['cycle']
            result['committed_state_version'] = result['state']['state_version']
            result['latest_seq'] = result['last_seq']
            result['initial_seq'] = self.conn.execute("SELECT min(seq) FROM v2_events WHERE session_id=? AND type='initial'",(sid,)).fetchone()[0]
            result['view_version'] = 'cursor_view_v1.1'
            result['snapshot_kind'] = 'initial' if at_seq == result['initial_seq'] else 'historical' if at_seq is not None else 'latest'
            if at_seq is not None:
                if at_seq < 1 or at_seq > row['last_seq']:
                    raise ValueError('invalid_cursor')
                boundary = self.conn.execute('SELECT seq,state FROM v2_boundaries WHERE session_id=? AND seq<=? ORDER BY seq DESC LIMIT 1', (sid,at_seq)).fetchone()
                state = json.loads(boundary['state'])
                # Changes inside a committed cycle are authoritative history. Apply each delta once.
                for e in self.conn.execute("SELECT data FROM v2_events WHERE session_id=? AND seq>? AND seq<=? ORDER BY seq", (sid,boundary['seq'],at_seq)):
                    event = json.loads(e[0])
                    if event['type'] in ('action','offer','counter','accepted','rejected','blocked','expired','trade','cycle_end','passed'):
                        state['cycle'] = event['cycle']
                        state['state_version'] = event.get('state_version',state['state_version'])
                    if event['type'] in ('command','interrupted'):
                        state['generation'] = event.get('generation',state['generation'])
                    payload = event['payload']
                    if event['type'] == 'trade':
                        for aid, values in payload['after'].items():
                            state['accounts'][aid] = {k: values[k] for k in ('quota','comp_paid','comp_received')}
                        state['trade_count'] += 1
                        state['offers'].pop(event['offer_id'],None)
                    elif event['type'] in ('offer','counter'):
                        state['offers'][event['offer_id']] = payload
                        state['offers'].pop(payload.get('parent_offer_id'),None)
                    elif event['type'] in ('rejected','expired','superseded'):
                        state['offers'].pop(event['offer_id'],None)
                result['state'] = state
                result['at_seq'] = at_seq
            result['metrics'] = metrics(result['config'], result['state'])
            end=at_seq if at_seq is not None else result['last_seq']
            bindings={a['id']:{k:a['policy'].get(k) for k in ('kind','strategy_version','model','connection_id','connection_version','model_config_version')}
                      for a in result['config']['agents']}
            mixed=False
            for event_row in self.conn.execute("SELECT data FROM v2_events WHERE session_id=? AND type='connection_rebound' AND seq<=? ORDER BY seq",(sid,end)):
                event=json.loads(event_row[0]);binding=event['payload'];aid=event['actor_id']
                if aid in bindings:
                    bindings[aid].update({k:binding.get(k) for k in ('model','connection_id','connection_version','config_hash')})
                    mixed=mixed or bool(binding.get('mixed_configuration'))
            result['model_bindings']=bindings
            result['mixed_configuration']=mixed
            return result

    def list(self, limit=100):
        with self.lock:
            ids = [r[0] for r in self.conn.execute('SELECT id FROM v2_sessions ORDER BY created_at DESC LIMIT ?', (min(200,limit),))]
        return [self.get(sid) for sid in ids]

    def progress(self, sid, kind, payload, actor=None, attempt=None):
        with self.transaction() as c:
            state = json.loads(c.execute('SELECT state FROM v2_sessions WHERE id=?',(sid,)).fetchone()[0])
            return self._append(c,sid,dict(type=kind,cycle=state['cycle']+1,state_version=state['state_version'],
                                          generation=state['generation'],actor_id=actor,cycle_attempt_id=attempt,
                                          visibility=[actor] if actor else 'public',payload=payload))

    def commit_cycle(self,sid,previous,candidate,events,attempt,policy_state=None):
        with self.transaction() as c:
            current = c.execute('SELECT state,status,config FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            current_state = json.loads(current['state'])
            if current_state['state_version'] != previous['state_version'] or current_state['generation'] != previous['generation'] or current['status'] not in ('running','pause_requested'):
                raise Conflict('stale_generation')
            config = json.loads(current['config'])
            candidate = deepcopy(candidate)
            candidate['policy_state'] = policy_state or {}
            for index,event in enumerate(events):
                if event['type']=='trade':
                    event=deepcopy(event)
                    event['payload']['message']='双方校验通过，本笔成交已随完整周期提交账本'
                if event['type']=='cycle_end':
                    event=deepcopy(event)
                    event['payload']['summary']=metrics(config,candidate)['summary']
                event = self._append(c,sid,dict(event,cycle_attempt_id=attempt))
                if event['type'] == 'trade':
                    self._samples(c,sid,config,candidate,event['seq'],event['timestamp'],'event_after',event['payload']['after'])
                if event['type'] == 'cycle_end':
                    self._samples(c,sid,config,candidate,event['seq'],event['timestamp'],'cycle_end')
                    c.execute('INSERT INTO v2_boundaries VALUES(?,?,?)',(sid,event['seq'],dumps(candidate)))
                if event['type']=='action':
                    aid = event['action_id']
                    raw = event['payload']['submitted']
                    old = c.execute('SELECT hash,committed FROM v2_actions WHERE session_id=? AND id=?',(sid,aid)).fetchone()
                    if old and old['hash'] != digest(raw):
                        raise Conflict('action_id_reused')
                    if old and old['committed']:
                        raise Conflict('action_already_committed')
                    c.execute('INSERT OR REPLACE INTO v2_actions VALUES(?,?,?,?,?,?,?,1)',
                              (sid,aid,digest(raw),event['actor_id'],candidate['cycle'],candidate['generation'],dumps(raw)))
                if self.fault:
                    self.fault('event',index)
            status,reason = 'running',None
            if current['status']=='pause_requested':
                status,reason='paused','pause_requested'
            if config['run']['cycle_limit'] and candidate['cycle']>=config['run']['cycle_limit']:
                status,reason='completed','cycle_limit'
                self._append(c,sid,dict(type='completed',cycle=candidate['cycle'],state_version=candidate['state_version'],
                                       generation=candidate['generation'],visibility='public',payload={'reason':reason}))
            c.execute('UPDATE v2_sessions SET state=?,status=?,reason=?,updated_at=? WHERE id=?',
                      (dumps(candidate),status,reason,now(),sid))
            if self.fault:
                self.fault('before_commit',None)
        return self.get(sid)

    def command(self,sid,body):
        cid,kind = body.get('command_id'),body.get('type')
        if not isinstance(cid,str) or not cid or len(cid)>160:
            raise ValueError('command_id_required')
        with self.transaction() as c:
            old = c.execute('SELECT hash,result FROM v2_commands WHERE session_id=? AND id=?',(sid,cid)).fetchone()
            if old:
                if old['hash']!=digest(body):
                    raise Conflict('command_id_reused')
                return json.loads(old['result'])
            row=c.execute('SELECT state,status FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            if row is None:
                raise KeyError(sid)
            state,status=json.loads(row['state']),row['status']
            if body.get('expected_version',state['state_version'])!=state['state_version']:
                raise Conflict('state_version_mismatch')
            reason=None
            if kind in ('start','resume') and status in ('created','paused','interrupted','failed'):
                status='running'
            elif kind=='step' and status in ('created','paused','interrupted','failed'):
                status='pause_requested'
            elif kind=='pause' and status in ('running','pause_requested'):
                status='pause_requested'
            elif kind=='pause' and status in ('created','paused'):
                status='paused'
            elif kind=='stop' and status not in ('completed','cancelled'):
                state['generation']+=1
                status,reason='cancelled','user_stop'
            else:
                raise Conflict('invalid_lifecycle_command')
            event=self._append(c,sid,dict(type='command',cycle=state['cycle'],state_version=state['state_version'],generation=state['generation'],command_id=cid,payload={'type':kind,'status':status},visibility='public'))
            c.execute('UPDATE v2_sessions SET state=?,status=?,reason=?,updated_at=? WHERE id=?',(dumps(state),status,reason,now(),sid))
            result={'id':sid,'command_id':cid,'status':status,'state_version':state['state_version'],'generation':state['generation'],'event_seq':event['seq']}
            c.execute('INSERT INTO v2_commands VALUES(?,?,?,?)',(sid,cid,digest(body),dumps(result)))
            return result

    def set_failed(self,sid,reason):
        with self.transaction() as c:
            c.execute("UPDATE v2_sessions SET status='failed',reason=?,updated_at=? WHERE id=? AND status IN ('running','pause_requested')",(reason,now(),sid))

    def finish(self,sid,reason,details=None):
        """Record a configured runtime boundary without inventing a ledger change."""
        with self.transaction() as c:
            row=c.execute('SELECT state,status FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            if not row:
                raise KeyError(sid)
            if row['status'] not in ('running','pause_requested'):
                return self.get(sid)
            state=json.loads(row['state'])
            self._append(c,sid,dict(type='completed',cycle=state['cycle'],state_version=state['state_version'],
                                   generation=state['generation'],visibility='public',
                                   payload={'reason':reason,**(details or {})}))
            c.execute("UPDATE v2_sessions SET status='completed',reason=?,updated_at=? WHERE id=?",(reason,now(),sid))
        return self.get(sid)

    def note(self,sid,kind,payload,actor=None,visibility='public'):
        with self.transaction() as c:
            row=c.execute('SELECT state FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            if not row:
                raise KeyError(sid)
            state=json.loads(row[0])
            return self._append(c,sid,dict(type=kind,cycle=state['cycle'],state_version=state['state_version'],
                                          generation=state['generation'],payload=payload,actor_id=actor,visibility=visibility))

    def active_seconds(self,sid,add=0):
        if add:
            with self.transaction() as c:
                c.execute('INSERT INTO v2_runtime VALUES(?,?) ON CONFLICT(session_id) DO UPDATE SET active_seconds=active_seconds+excluded.active_seconds',
                          (sid,max(0,float(add))))
        with self.lock:
            row=self.conn.execute('SELECT active_seconds FROM v2_runtime WHERE session_id=?',(sid,)).fetchone()
            return row[0] if row else 0.0

    def call_limit(self,sid,run,elapsed=0):
        """Return a stop reason and coverage; monetary limits use reported costs only."""
        with self.lock:
            count=self.conn.execute('SELECT count(*) FROM v2_calls WHERE session_id=?',(sid,)).fetchone()[0]
            details={'attempts':count,'active_seconds':round(elapsed,6)}
            if run.get('max_duration_s') is not None and elapsed>=float(run['max_duration_s']):
                return 'duration_limit',details
            if run.get('max_calls') is not None and count>=run['max_calls']:
                return 'max_calls',details
            budget=run.get('model_cost_limit') or run.get('cost_limit')
            if budget is not None:
                known=Decimal(0)
                unknown=0
                for row in self.conn.execute("SELECT json_extract(data,'$.cost_status'),json_extract(data,'$.amount'),json_extract(data,'$.currency'),json_extract(data,'$.ended_at') FROM v2_calls WHERE session_id=?",(sid,)):
                    if row[3] is None:
                        continue
                    if row[0] not in ('confirmed','estimated') or row[1] is None or row[2]!=budget['currency']:
                        unknown+=1
                    else:
                        known+=Decimal(row[1])
                details.update(known_cost=str(known),currency=budget['currency'],unknown_attempts=unknown,
                               cost_coverage='partial' if unknown else 'complete',
                               budget_semantics='reported_cost_stop; last_request_may_exceed_remaining_amount')
                if unknown:
                    return 'model_cost_unknown',details
                if known>=Decimal(budget['amount']):
                    return 'model_cost_limit',details
            return None,details

    def reserve_call(self,sid,item,run,elapsed=0):
        from nego_v2.model_gateway import GatewayError
        with self.transaction() as c:
            status=c.execute('SELECT status FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            if not status or status[0] not in ('running','pause_requested'):
                raise GatewayError('cancelled','场次已结束，不再发送模型请求')
            reason,details=self.call_limit(sid,run,elapsed)
            if reason:
                raise GatewayError(reason,'运行限额已命中：'+reason)
            c.execute('INSERT INTO v2_calls VALUES(?,?,?,?,?)',(item['call_attempt_id'],sid,item.get('owner_kind'),item.get('owner_id'),dumps(item)))

    def events(self,sid,after=0,limit=200,tail=None,negotiation_id=None,offer_id=None,until=None,event_type=None):
        limit=max(1,min(500,limit))
        with self.lock:
            snap=self.get(sid)
            end=min(until if until is not None else snap['last_seq'],snap['last_seq'])
            if event_type:
                if event_type != 'trade':
                    raise ValueError('unsupported_event_type_filter')
                terms=['session_id=?','type=?','seq>?','seq<=?']
                args=[sid,event_type,after,end]
                if negotiation_id:terms.append('negotiation_id=?');args.append(negotiation_id)
                if offer_id:terms.append('offer_id=?');args.append(offer_id)
                count=max(1,min(500,tail)) if tail else limit
                order='DESC' if tail else 'ASC'
                rows=self.conn.execute('SELECT data FROM v2_events INDEXED BY v2_event_type WHERE '+' AND '.join(terms)+' ORDER BY seq '+order+' LIMIT ?',(*args,count+1)).fetchall()
                events=[json.loads(row[0]) for row in rows[:count]]
                if tail:events.reverse()
                more=len(rows)>count
                cursor=events[-1]['seq'] if more and not tail else end
                scanned_from=events[0]['seq']-1 if tail and more else after
                return dict(events=events,next_cursor=cursor,has_more=more,scanned_from=scanned_from,scanned_to=cursor,
                            committed_state_version=snap['committed_state_version'],last_seq=snap['last_seq'],event_type=event_type)
            if tail:
                after=max(after,end-min(500,tail))
            if negotiation_id or offer_id:
                terms=['session_id=?','seq>?','seq<=?']
                args=[sid,after,end]
                if negotiation_id:terms.append('negotiation_id=?');args.append(negotiation_id)
                if offer_id:terms.append('offer_id=?');args.append(offer_id)
                index='v2_chain' if negotiation_id else 'v2_offer_events'
                rows=self.conn.execute('SELECT data FROM v2_events INDEXED BY '+index+' WHERE '+' AND '.join(terms)+' ORDER BY seq LIMIT ?',(*args,limit+1)).fetchall()
                events=[json.loads(row[0]) for row in rows[:limit]]
                more=len(rows)>limit
                cursor=events[-1]['seq'] if more else end
                return dict(events=events,next_cursor=cursor,has_more=more,scanned_from=after,scanned_to=cursor,
                            committed_state_version=snap['committed_state_version'],last_seq=snap['last_seq'])
            rows=self.conn.execute('SELECT data FROM v2_events WHERE session_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?', (sid,after,end,limit)).fetchall()
            scanned=[json.loads(row[0]) for row in rows]
            cursor=scanned[-1]['seq'] if scanned else end
            events=[e for e in scanned if (not negotiation_id or e['payload'].get('negotiation_id')==negotiation_id) and (not offer_id or e.get('offer_id')==offer_id)]
            return dict(events=events,next_cursor=cursor,has_more=cursor<end,scanned_from=after,scanned_to=cursor,
                        committed_state_version=snap['committed_state_version'],last_seq=snap['last_seq'])

    def event(self,sid,seq):
        with self.lock:
            row=self.conn.execute('SELECT data FROM v2_events WHERE session_id=? AND seq=?',(sid,seq)).fetchone()
            if not row: raise KeyError(seq)
            return json.loads(row[0])

    def relations(self,sid,aid,until=None,limit=50,before=None):
        limit=max(1,min(100,limit))
        with self.lock:
            current=self.get(sid)
            end=min(until if until is not None else current['last_seq'],current['last_seq'])
            page_end=min(end,before) if before is not None else end
            snap=self.get(sid,end)
            if aid not in snap['state']['accounts']:raise KeyError(aid)
            rows=self.conn.execute('''SELECT e.data FROM v2_relations r JOIN v2_events e ON e.session_id=r.session_id AND e.seq=r.seq
                WHERE r.session_id=? AND r.agent_id=? AND r.seq<=? ORDER BY r.seq DESC LIMIT ?''',(sid,aid,page_end,limit+1)).fetchall()
            events=[json.loads(r[0]) for r in rows[:limit]][::-1]
            pending=[]
            for offer in snap['state']['offers'].values():
                if aid in (offer['from_id'],offer['to_id']):
                    match=self.conn.execute("SELECT seq FROM v2_events WHERE session_id=? AND offer_id=? AND type IN ('offer','counter') ORDER BY seq DESC LIMIT 1",(sid,offer['offer_id'])).fetchone()
                    pending.append({**offer,'event_seq':match[0] if match else None})
            count=self.conn.execute('SELECT count(*) FROM v2_relations WHERE session_id=? AND agent_id=? AND seq<=?',(sid,aid,end)).fetchone()[0]
            return {'events':events,'pending':pending[:100],'has_more':len(rows)>limit,'pending_truncated':len(pending)>100,'total_events':count,'shown_events':len(events),
                    'next_cursor':events[0]['seq']-1 if events else 0,'until_seq':end,'committed_state_version':current['committed_state_version']}

    def series(self,sid,aid,after=0,limit=200,granularity='cycle',tail=None,until=None,from_cycle=None):
        limit=max(1,min(500,limit))
        with self.lock:
            snap=self.get(sid)
            if aid not in snap['state']['accounts']: raise KeyError(aid)
            end=min(until if until is not None else snap['last_seq'],snap['last_seq'])
            kind=" AND kind IN ('initial','cycle_end')" if granularity=='cycle' else ''
            query='SELECT seq,data FROM v2_samples WHERE session_id=? AND agent_id=? AND seq>? AND seq<=?'+kind
            args=[sid,aid,after,end]
            if from_cycle is not None:
                query+=' AND cycle>=?'
                args.append(from_cycle)
            rows=self.conn.execute(query+(' ORDER BY seq DESC LIMIT ?' if tail else ' ORDER BY seq LIMIT ?'),(*args,min(limit,tail) if tail else limit)).fetchall()
            if tail: rows=list(reversed(rows))
            points=[json.loads(r['data']) for r in rows]
            cursor=points[-1]['event_seq'] if points else end
            more=self.conn.execute('SELECT 1 FROM v2_samples WHERE session_id=? AND agent_id=? AND seq>? AND seq<=?'+kind+' LIMIT 1',(sid,aid,cursor,end)).fetchone() is not None
            return dict(points=points,next_cursor=cursor,has_more=more,committed_state_version=snap['committed_state_version'],metrics_version=snap['metrics']['metrics_version'],
                        scanned_from=after,scanned_to=end,granularity=granularity,units=snap['metrics']['units'])

    def record_call(self,sid,item):
        with self.transaction() as c:
            item=deepcopy(item)
            # Provider completion time is not the time a later invoice became
            # known. Only this store supplies cost-version effective times;
            # supplied history/timestamps cannot backdate a correction.
            cost_fields=('cost_status','amount','currency','cost_source','pricing_version','cost_reason')
            for key in ('cost_history','cost_updated_at','cost_version','known_at'):
                item.pop(key,None)
            previous=None
            old=c.execute('SELECT session_id,owner_kind,owner_id,data FROM v2_calls WHERE id=?',(item['call_attempt_id'],)).fetchone()
            if old:
                if (old['session_id'],old['owner_kind'],old['owner_id']) != (sid,item.get('owner_kind'),item.get('owner_id')):
                    raise Conflict('call_attempt_owner_conflict')
                previous=json.loads(old['data'])
                history=deepcopy(previous.get('cost_history',[]))
                changed=any(previous.get(k)!=item.get(k) for k in cost_fields)
                if previous.get('ended_at') and changed:
                    history.append({**{k:previous.get(k) for k in cost_fields},
                                    'ended_at':previous.get('ended_at'),
                                    'known_at':previous.get('cost_updated_at'),
                                    'cost_version':previous.get('cost_version')})
                if history:
                    item['cost_history']=history
                if previous.get('ended_at') and not changed and previous.get('cost_updated_at'):
                    item['cost_updated_at']=previous['cost_updated_at']
                    item['cost_version']=previous.get('cost_version',1)
            if item.get('ended_at') and 'cost_updated_at' not in item:
                from datetime import timedelta
                known=datetime.now(timezone.utc)
                # Sub-millisecond cost times conservatively avoid exposing a
                # correction to an earlier event in the same timestamp bucket.
                if previous and previous.get('cost_updated_at'):
                    try:known=max(known,datetime.fromisoformat(previous['cost_updated_at'].replace('Z','+00:00'))+timedelta(microseconds=1))
                    except (ValueError,TypeError):pass
                item['cost_updated_at']=known.isoformat(timespec='microseconds')
                item['cost_version']=(previous.get('cost_version',0) or 0)+1 if previous else 1
            c.execute('INSERT INTO v2_calls VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data',
                      (item['call_attempt_id'],sid,item.get('owner_kind'),item.get('owner_id'),dumps(item)))

    def calls(self,sid=None,owner_id=None):
        with self.lock:
            query='SELECT data FROM v2_calls WHERE '+('session_id=?' if sid is not None else 'owner_id=?')+' ORDER BY rowid'
            return [json.loads(r[0]) for r in self.conn.execute(query,(sid if sid is not None else owner_id,))]

    def save_intake(self,draft):
        with self.transaction() as c:
            c.execute('INSERT INTO v2_intakes VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at', (draft['intake_id'],dumps(draft),now()))
        return draft

    def get_intake(self,iid):
        with self.lock:
            row=self.conn.execute('SELECT data FROM v2_intakes WHERE id=?',(iid,)).fetchone()
            if not row: raise KeyError(iid)
            return json.loads(row[0])

    def list_intakes(self):
        with self.lock:
            return [json.loads(r[0]) for r in self.conn.execute('SELECT data FROM v2_intakes ORDER BY updated_at DESC LIMIT 100')]

    def rebuild_samples(self,sid):
        """Rebuild only derived samples from verified committed domain events.

        The original state, boundaries and events are immutable inputs. A failure
        restores the previous sample table, including any pre-existing damage.
        """
        from nego_v2.evaluation import evaluate_trade, assert_invariants
        known={'initial','action','offer','counter','accepted','rejected','blocked','expired','superseded','trade','cycle_end','passed',
               'cycle_started','request_started','reply_received','cycle_aborted','interrupted','command','connection_rebound','completed'}
        with self.transaction() as c:
            row=c.execute('SELECT config,state,last_seq FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            if row is None:
                raise KeyError(sid)
            config,authoritative=json.loads(row['config']),json.loads(row['state'])
            state=initial_state(config)
            previous_count=c.execute('SELECT count(*) FROM v2_samples WHERE session_id=?',(sid,)).fetchone()[0]
            c.execute('DELETE FROM v2_samples WHERE session_id=?',(sid,))
            last_seq,last_cycle,last_version=0,0,0
            seen_initial=False
            sample_count=0
            for stored in c.execute('SELECT data FROM v2_events WHERE session_id=? ORDER BY seq',(sid,)):
                event=json.loads(stored[0])
                seq,kind=event.get('seq'),event.get('type')
                if seq!=last_seq+1 or kind not in known or event.get('session_id')!=sid:
                    raise Conflict('rebuild_invalid_event_sequence_or_type')
                last_seq=seq
                payload=event['payload']
                if kind=='initial':
                    if seen_initial or seq!=1 or event['cycle']!=0 or event['state_version']!=0 or payload.get('config_hash')!=config['config_hash']:
                        raise Conflict('rebuild_invalid_initial_state')
                    seen_initial=True
                    self._samples(c,sid,config,state,seq,event['timestamp'],'initial')
                    sample_count+=len(state['accounts'])
                elif not seen_initial:
                    raise Conflict('rebuild_missing_initial_state')
                elif kind=='trade':
                    if event['cycle']!=last_cycle+1 or event['state_version']!=last_version+1:
                        raise Conflict('rebuild_trade_outside_commit_cycle')
                    state['cycle']=event['cycle']
                    state['state_version']=event['state_version']
                    result=evaluate_trade(config,state,payload)
                    if (not result['ok'] or result['before']!=payload.get('before') or result['after']!=payload.get('after')
                            or result['delta_utility']!=payload.get('delta_utility')):
                        raise Conflict('rebuild_trade_values_inconsistent')
                    state['accounts'].update(deepcopy(result['accounts_after']))
                    state['trade_count']+=1
                    assert_invariants(config,state)
                    if payload.get('trade_index',state['trade_count'])!=state['trade_count']:
                        raise Conflict('rebuild_trade_order_inconsistent')
                    # Derive fresh metric rows, never copy the saved sample or payload row.
                    calculated=metrics(config,state)['agents']
                    involved={aid:calculated[aid] for aid in result['after']}
                    self._samples(c,sid,config,state,seq,event['timestamp'],'event_after',involved)
                    sample_count+=len(involved)
                elif kind=='cycle_end':
                    if event['cycle']!=last_cycle+1 or event['state_version']!=last_version+1:
                        raise Conflict('rebuild_cycle_boundary_inconsistent')
                    state['cycle']=last_cycle=event['cycle']
                    state['state_version']=last_version=event['state_version']
                    assert_invariants(config,state)
                    if payload.get('summary')!=metrics(config,state)['summary']:
                        raise Conflict('rebuild_cycle_summary_inconsistent')
                    boundary=c.execute('SELECT state FROM v2_boundaries WHERE session_id=? AND seq=?',(sid,seq)).fetchone()
                    if not boundary:
                        raise Conflict('rebuild_missing_commit_boundary')
                    saved=json.loads(boundary[0])
                    if any(saved.get(key)!=state[key] for key in ('accounts','cycle','state_version','trade_count')):
                        raise Conflict('rebuild_commit_boundary_inconsistent')
                    self._samples(c,sid,config,state,seq,event['timestamp'],'cycle_end')
                    sample_count+=len(state['accounts'])
                if self.fault:
                    self.fault('rebuild_event',seq)
            if (not seen_initial or last_seq!=row['last_seq'] or last_cycle!=state['cycle']
                    or any(authoritative.get(key)!=state[key] for key in ('accounts','cycle','state_version','trade_count'))):
                raise Conflict('rebuild_authoritative_state_inconsistent')
            if self.fault:
                self.fault('rebuild_before_commit',None)
            fingerprint=hashlib.sha256()
            for point in c.execute('SELECT data FROM v2_samples WHERE session_id=? ORDER BY agent_id,seq',(sid,)):
                fingerprint.update(point[0].encode('utf-8'))
                fingerprint.update(b'\n')
            report={'session_id':sid,'metrics_version':metrics(config,state)['metrics_version'],'previous_samples':previous_count,
                    'rebuilt_samples':sample_count,'events_checked':last_seq,'cycles_checked':last_cycle,
                    'trades_checked':state['trade_count'],'samples_sha256':fingerprint.hexdigest(),
                    'authority_unchanged':True,'rebuild_source':'initial_config_and_verified_committed_trade_deltas'}
        return report

    def backup(self,target):
        target=self.paths.checked(target)
        if target.exists(): raise FileExistsError(target)
        self.paths.directory(target.parent)
        with self.lock,closing(sqlite3.connect(target)) as dest:
            self.conn.backup(dest)
        return str(target)

    def close(self):
        with self.lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None
            if not self.owner.closed:
                self.owner.close()
