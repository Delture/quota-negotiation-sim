"""Shared CLI/HTTP scheduler: frozen authorized views, candidate cycles, serial control."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from decimal import Decimal
import json
import threading
import time
from uuid import uuid4

from nego_v2.engine_v2 import advance
from nego_v2.evaluation import metrics
from nego_v2.model_gateway import Gateway, GatewayError
from nego_v2.policies import agent_view, rule_action, parse_action, SYSTEM_PROMPT
from nego_v2.scenario import normalize
from nego_v2.storage_v2 import Conflict, digest, dumps, now
from nego_v2.connections import ConnectionRegistry
from nego_v2.concession import candidates, rule_decide, hybrid_decide, hybrid_context, HYBRID_SYSTEM_PROMPT
from nego_v2 import projections


class SessionService:
    def __init__(self,store):
        self.store=store
        self.lock=threading.RLock()
        self.workers={}
        self.cancels={}
        self.connections={}
        self.registry=ConnectionRegistry(store)
        self.bindings={}
        self.cost_gates={}
        self.active_started={}
        self.closed=False
        self.solvers={}
        self.solver_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='reference')

    def connect(self,settings):
        result=self.registry.save(settings)
        if result['ready']:
            self.connections[result['connection_id']]=self.registry.gateway(result['connection_id'])
        return result

    def bind(self,sid,agent_id,connection_id):
        """Replace a runtime credential reference without rewriting a frozen scenario."""
        with self.lock:
            snap=self.store.get(sid)
            if snap['status'] not in ('created','paused','interrupted','failed'):
                raise Conflict('connection_binding_requires_boundary')
            agent=next((a for a in snap['config']['agents'] if a['id']==agent_id),None)
            if agent is None or agent['policy']['kind'] not in ('model','pi','hybrid'):
                raise ValueError('model_agent_required')
            self.registry.gateway(connection_id)
            with self.store.transaction():
                result=self.registry.bind(sid,agent_id,connection_id)
                self.store.note(sid,'connection_rebound',result,agent_id,[agent_id])
            return result

    def _gateway(self,sid,agent):
        policy=agent['policy']
        return self.registry.resolve(sid,agent['id'],{'connection_id':policy['connection_id'],
                       'connection_version':policy.get('connection_version')} if policy.get('connection_id') else None)

    def _elapsed(self,sid):
        elapsed=self.store.active_seconds(sid)
        started=self.active_started.get(sid)
        return elapsed+(time.monotonic()-started if started is not None else 0)

    def create(self,config,request_id=None):
        config=normalize(config)
        for agent in config['agents']:
            if agent['policy']['kind'] in ('model','pi','hybrid'):
                policy=agent['policy']
                if not policy.get('connection_id'): raise ValueError('模型策略需选择连接中心中的连接')
                connection=self.registry.get(policy['connection_id'],policy.get('connection_version'))
                self.registry.gateway(connection['connection_id'],connection['connection_version'])
                policy.update(connection_version=connection['connection_version'],model_config_version=connection['config_hash'],
                              model=connection['model'],connection_config={k:connection.get(k) for k in ('base_url','model','protocol','pricing','timeout_s','retries','max_tokens','temperature','context_chars')})
        config=normalize(config)
        self.store.ensure_model_schema(config)
        with self.store.transaction():
            result=self.store.create(config,request_id=request_id)
            if result['status']=='created':
                for agent in config['agents']:
                    if agent['policy']['kind'] in ('model','pi','hybrid'):
                        self.registry.bind(result['id'],agent['id'],agent['policy']['connection_id'],agent['policy']['connection_version'])
        self.reference(config)
        return result

    def command(self,sid,body):
        with self.lock:
            if self.closed: raise Conflict('service_closed')
            if body.get('type') in ('start','resume','step'):
                config=self.store.get(sid)['config']
                try:
                    if any(a['policy']['kind'] in ('model','pi','hybrid') and self._gateway(sid,a) is None for a in config['agents']):
                        raise GatewayError('connection_missing','连接缺失')
                except GatewayError as exc:
                    raise Conflict('connection_missing: 模型恢复需重新提供凭据并绑定企业；'+str(exc)) from None
            result=self.store.command(sid,body)
            if body['type']=='stop':
                self.cancels.setdefault(sid,threading.Event()).set()
            elif body['type'] in ('start','resume','step'):
                self._ensure_worker(sid)
            return result

    def _ensure_worker(self,sid):
        if sid in self.workers and self.workers[sid].is_alive(): return
        cancel=threading.Event()
        self.cancels[sid]=cancel
        thread=threading.Thread(target=self._work,args=(sid,cancel),name='session-'+sid[:8],daemon=True)
        self.workers[sid]=thread
        thread.start()

    def _decide(self,sid,config,state,agent,attempt,cancel,queued):
        aid,policy=agent['id'],agent['policy']
        view=agent_view(config,state,aid)
        memory=deepcopy(state.get('policy_state',{}).get('agents',{}).get(aid,{}))
        strategy_settings={**policy.get('settings',{}),**({'beta':policy['beta']} if 'beta' in policy else {})}
        from nego_v2.decision_evidence import capsule
        decision_capsule=capsule(view,memory,strategy_settings)
        next_memory=memory
        audit=None
        self.store.progress(sid,'request_started',{'policy':policy['kind'],'observed_state_version':state['state_version']},aid,attempt)
        if aid in queued:
            action=queued[aid]
        elif policy['kind']=='scripted':
            action=deepcopy(policy.get('actions',{}).get(str(state['cycle']+1),{'action':'pass','reason':'固定案例等待周期'}))
            selector=action.pop('offer_from',None)
            if selector:
                matches=[o for o in view['inbox'] if o['from_id']==selector]
                action['offer_id']=matches[-1]['offer_id'] if matches else 'unknown'
        elif policy['kind']=='manual':
            action={'action':'pass','reason':'等待人工动作'}
        elif policy['kind'] in ('rule','mock'):
            action=rule_action(view,mock=policy['kind']=='mock')
        elif policy['kind']=='rule_concession':
            action,next_memory,audit=rule_decide(view,memory,strategy_settings)
            # Exact input, version, set hash and selection reproduce rule candidates;
            # a 100-firm rule run need not persist the same full table every cycle.
            audit.pop('candidates',None)
        else:
            gateway=self._gateway(sid,agent)
            if gateway is None:
                raise GatewayError('connection_missing','恢复模型运行需重新提供凭据并绑定连接')
            # Stateless requests rebuild a bounded, explicitly persisted application input.
            history=self.store.events(sid,tail=100)['events']
            visible=[value for e in history if (value:=projections.event(e,{'role':'agent','agent_id':aid,'session_id':sid})) is not None][-8:]
            safe_history=[{'type':e['type'],'cycle':e['cycle'],'offer_id':e.get('offer_id'),
                           'own_result':{k:v for k,v in e['payload'].get('after',{}).get(aid,{}).items() if k!='baseline_id'},
                           'reason':e['payload'].get('reason'),'code':e['payload'].get('code')} for e in visible]
            messages=[{'role':'system','content':SYSTEM_PROMPT},
                      {'role':'user','content':dumps({'view':view,'history':safe_history,'context_version':'window8_v1'})}]
            parser=parse_action
            selected={}
            if policy['kind']=='hybrid':
                bundle=candidates(view,memory,strategy_settings)
                audit={'candidate_version':bundle['version'],'candidate_hash':bundle['hash'],
                       'candidates':bundle['candidates'],'coverage':bundle.get('coverage'),'selection_status':'awaiting_model'}
                messages=[{'role':'system','content':HYBRID_SYSTEM_PROMPT},
                          {'role':'user','content':dumps({'view':view,'history':safe_history,'candidate_set':hybrid_context(bundle),
                                                       'context_version':'window8_v1','strategy_version':'hybrid_choice_v1'})}]
                def choose(raw):
                    try:
                        choice,updated,selection=hybrid_decide(raw,bundle)
                    except ValueError as exc:
                        if str(exc) in ('unknown_candidate_id','candidate_beta_mismatch'):
                            raise GatewayError(str(exc),'模型引用的候选或让步档位不属于本次候选集') from None
                        raise
                    selected.update(memory=updated,audit=selection)
                    return choice
                parser=choose
            try:
                monetary=config['run'].get('model_cost_limit') or config['run'].get('cost_limit')
                # A monetary stop reads each completed request before another starts.
                # It cannot promise a hard provider bill cap for an unknown last request.
                gate=self.cost_gates.setdefault(sid,threading.Lock()) if monetary is not None else nullcontext()
                with gate:
                    action,_=gateway.request(messages,owner_kind='negotiation',owner_id=aid,cycle_attempt_id=attempt,cancel=cancel,
                                             on_attempt=lambda record:self.store.record_call(sid,record),parse=parser,
                                             reserve_attempt=lambda record:self.store.reserve_call(sid,record,config['run'],self._elapsed(sid)),
                                             timeout_s=config['run']['timeout_s'],retries=config['run']['retries'])
                if selected:
                    next_memory=selected['memory']
                    audit={**(audit or {}),**selected['audit'],'selection_status':'selected'}
            except GatewayError as exc:
                action={'action':'pass','reason':str(exc),'code':exc.code}
                if audit is not None:audit.update(selection_status='failed',failure_code=exc.code)
                if exc.code in ('max_calls','model_cost_limit','model_cost_unknown','duration_limit','call_budget_exceeded',
                                'connection_call_limit','connection_owner_limit','connection_cost_limit','connection_cost_unknown'):
                    action['_runtime_limit']=exc.code
        if not isinstance(action,dict): action={'action':'pass','reason':'invalid_format','code':'invalid_format'}
        action.setdefault('action_id',f'{sid}:c{state["cycle"]+1}:g{state["generation"]}:{aid}')
        action.setdefault('generation',state['generation'])
        action.setdefault('observed_state_version',state['state_version'])
        self.store.progress(sid,'reply_received',{'status':'waiting_adjudication','action':action,'actual_input':view,
                                               'strategy_version':policy.get('strategy_version','rule_v2' if policy['kind']=='rule' else 'model_direct_v1'),
                                               'candidate_audit':audit,'decision_capsule':decision_capsule},aid,attempt)
        return action,next_memory

    def _queued(self,sid,state):
        with self.store.lock:
            rows=self.store.conn.execute('SELECT actor,data FROM v2_actions WHERE session_id=? AND cycle=? AND generation=? AND committed=0',
                                          (sid,state['cycle']+1,state['generation'])).fetchall()
        return {r['actor']:json.loads(r['data']) for r in rows}

    def run_cycle(self,sid,cancel=None):
        started=time.monotonic()
        with self.lock:
            if sid in self.active_started:
                raise Conflict('session_cycle_already_active')
            self.active_started[sid]=started
        try:
            return self._run_cycle(sid,cancel)
        finally:
            elapsed=time.monotonic()-started
            self.active_started.pop(sid,None)
            self.store.active_seconds(sid,add=elapsed)

    def _run_cycle(self,sid,cancel=None):
        cancel=cancel or threading.Event()
        snap=self.store.get(sid)
        state,config=snap['state'],snap['config']
        if snap['status'] not in ('running','pause_requested'): return snap
        reason,details=self.store.call_limit(sid,config['run'],self._elapsed(sid))
        if reason:
            return self.store.finish(sid,reason,details)
        attempt=uuid4().hex
        self.store.progress(sid,'cycle_started',{'observed_state_version':state['state_version']},attempt=attempt)
        queued=self._queued(sid,state)
        actions={}
        memories={}
        count=min(config['run']['concurrency'],len(config['agents']))
        # At most K outstanding tasks; avoids building an unbounded future queue.
        with ThreadPoolExecutor(max_workers=count,thread_name_prefix='policy') as pool:
            agents=iter(config['agents'])
            while not cancel.is_set():
                batch=[]
                for _ in range(count):
                    agent=next(agents,None)
                    if agent is None: break
                    batch.append((agent['id'],pool.submit(self._decide,sid,config,state,agent,attempt,cancel,queued)))
                if not batch: break
                for aid,future in batch:
                    actions[aid],memories[aid]=future.result()
                if any(action.get('_runtime_limit') for action in actions.values()):
                    break
        if cancel.is_set():
            self.store.progress(sid,'cycle_aborted',{'code':'stale_generation','reason':'cancelled'},attempt=attempt)
            return self.store.get(sid)
        denied=next((action['_runtime_limit'] for action in actions.values() if action.get('_runtime_limit')),None)
        if denied:
            self.store.progress(sid,'cycle_aborted',{'code':denied,'reason':'runtime_limit_candidate_discarded'},attempt=attempt)
            _,details=self.store.call_limit(sid,config['run'],self._elapsed(sid))
            return self.store.finish(sid,denied,details)
        candidate,events=advance(config,state,actions)
        try:
            result=self.store.commit_cycle(sid,state,candidate,events,attempt,policy_state={'kind':'deterministic_frozen_view','context_version':'window8_v1','agents':memories})
        except BaseException:
            self.store.progress(sid,'cycle_aborted',{'code':'commit_failed','reason':'candidate_discarded'},attempt=attempt)
            raise
        reason,details=self.store.call_limit(sid,config['run'],self._elapsed(sid))
        return self.store.finish(sid,reason,details) if reason else result

    def _work(self,sid,cancel):
        try:
            while not cancel.is_set() and not self.closed:
                snap=self.store.get(sid)
                if snap['status'] not in ('running','pause_requested'): break
                snap=self.run_cycle(sid,cancel)
                if snap['status'] not in ('running','pause_requested'): break
                wait_started=time.monotonic()
                cancel.wait(snap['config']['run']['interval_ms']/1000)
                self.store.active_seconds(sid,add=time.monotonic()-wait_started)
        except Exception as exc:
            # Transport exceptions are already sanitized by the gateway.
            self.store.set_failed(sid,f'{type(exc).__name__}: {exc}')
        finally:
            # A resume/step may arrive after commit but before this worker exits.
            # Re-check under the same control lock so that wake-up is not lost.
            with self.lock:
                if self.workers.get(sid) is threading.current_thread():
                    self.workers.pop(sid,None)
                if not self.closed and not cancel.is_set():
                    current=self.store.get(sid)
                    if current['status'] in ('running','pause_requested'):
                        self._ensure_worker(sid)

    def submit_action(self,sid,body):
        aid=body.get('actor_id')
        action=deepcopy(body.get('action'))
        action_id=body.get('action_id')
        if not isinstance(aid,str) or not isinstance(action,dict) or not isinstance(action_id,str) or not action_id or len(action_id)>160:
            raise ValueError('invalid_action')
        with self.store.transaction() as c:
            snap=self.store.get(sid)
            state=snap['state']
            old=c.execute('SELECT * FROM v2_actions WHERE session_id=? AND id=?',(sid,action_id)).fetchone()
            if old:
                recorded=json.loads(old['data'])
                normalized=deepcopy(action)
                normalized.update(action_id=action_id,generation=old['generation'],observed_state_version=recorded.get('observed_state_version'))
                if (old['hash']!=digest(normalized) or old['actor']!=aid or old['cycle']!=body.get('cycle')
                        or old['generation']!=body.get('generation')):
                    raise Conflict('action_id_reused')
                return {'action_id':action_id,'status':'already_recorded'}
            if aid not in state['accounts']:
                raise ValueError('invalid_action')
            if (body.get('cycle')!=state['cycle']+1 or body.get('generation')!=state['generation']
                    or snap['status'] in ('cancelled','completed')):
                raise Conflict('stale_generation')
            existing=c.execute('SELECT id FROM v2_actions WHERE session_id=? AND actor=? AND cycle=? AND generation=?',
                               (sid,aid,body['cycle'],body['generation'])).fetchone()
            if existing:
                raise Conflict('actor_cycle_action_already_recorded')
            action.update(action_id=action_id,generation=state['generation'],observed_state_version=state['state_version'])
            c.execute('INSERT INTO v2_actions VALUES(?,?,?,?,?,?,?,0)',(sid,action_id,digest(action),aid,body['cycle'],body['generation'],dumps(action)))
        return {'action_id':action_id,'status':'queued'}

    def reference(self,config):
        key=config['config_hash']+':'+config['model_version']+':relaxed_dp_v1'
        with self.lock:
            if key not in self.solvers:
                self.solvers[key]={'status':'waiting','key':key,'scope':'全信息福利松弛上界：忽略预算、初始产权、逐笔个体理性与交易可达性；允许重新分配公共池且可不分完供给。不作为企业策略输入，也不证明均衡。'}
                self.solver_pool.submit(self._solve,config,key)
            return deepcopy(self.solvers[key])

    from nego_v2.electricity import precise_decimal

    @precise_decimal
    def _solve(self,config,key):
        try:
            # Each enterprise has at most two constant marginal blocks. Sorting
            # those blocks solves the relaxed concave problem without O(supply).
            base=Decimal(config['money']['base_fee'])
            blocks=[]
            quotas={a['id']:0 for a in config['agents']}
            agents={a['id']:a for a in config['agents']}
            welfare=-sum(Decimal(a['h'])*a['m'] for a in agents.values())
            for aid,a in agents.items():
                if a['m']:
                    blocks.append((-(Decimal(a['a'])+Decimal(a['h'])-base),aid,0,a['m']))
                if a['d']>a['m']:
                    blocks.append((-(Decimal(a['b'])-base),aid,1,a['d']-a['m']))
            from nego_v2.electricity import supply_ticks, active as is_energy, energy
            supply=supply_ticks(config)
            for negative,aid,segment,capacity in sorted(blocks):
                if supply<=0 or negative>0:
                    break
                quantity=min(capacity,supply)
                welfare-=negative*quantity
                quotas[aid]+=quantity
                supply-=quantity
            with self.lock:
                self.solvers[key].update(status='upper_bound',welfare=str(welfare),allocation=quotas,solver_version='relaxed_dp_v1')
                if is_energy(config):
                    self.solvers[key].update(allocation_kwh={aid:energy(config,qty) for aid,qty in quotas.items()},
                        quantity_encoding='integer_quanta',scope=self.solvers[key]['scope']+' 电量模型另放松硬保底，仅为上界。')
        except Exception as exc:
            with self.lock: self.solvers[key].update(status='failed',error=str(exc))

    def close(self):
        with self.lock:
            self.closed=True
            for cancel in self.cancels.values(): cancel.set()
            workers=list(self.workers.values())
        for worker in workers:
            worker.join(timeout=15)
        if any(w.is_alive() for w in workers):
            raise RuntimeError('worker_shutdown_timeout')
        self.solver_pool.shutdown(wait=True)
