"""G1.1 journeys in the real Go WebView via this project's acceptance bridge.

No browser is launched. Product mutations use rendered controls; HTTP reads only
verify results. DOM clicks are NOT trusted keyboard or human usability evidence.
The parent runner activates RuntimePaths before exercise creates a loopback fake
gateway. All fixtures, exports, captures, logs and reports stay under evidence.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ui_native_acceptance import NativeUI, run
from runtime_paths import RuntimePaths
from scenario import preset
from concession import candidates


def save(ui, name, value):
    path = ui.evidence / name
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    return str(path)


def close(ui, selector):
    if ui.evaluate(f'!!document.querySelector({json.dumps(selector)})?.open'):
        ui.click(selector + ' .dialog-header button')


def ready(ui):
    ui.wait('!!window.NegoWorkbench && document.readyState==="complete"')
    ui.evaluate('window.__g11Errors=[];window.addEventListener("error",e=>window.__g11Errors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__g11Errors.push(String(e.reason)));return true;')


def import_config(ui, config, label, start=True):
    close(ui, '#connections-dialog');close(ui, '#intake-dialog')
    ui.click('#nav-negotiate')
    if not ui.evaluate('document.querySelector("#scenario-dialog").open'):
        ui.click('#new-scenario')
    payload = json.dumps(config, ensure_ascii=False)
    save(ui, label + '-config.json', config)
    ui.inject_file(label + '.json', payload)
    ui.wait('document.querySelector("#config-name").value===' + json.dumps(config['name']))
    previous = ui.state().get('session_id')
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id && window.NegoWorkbench.getState().session_id!==' + json.dumps(previous))
    sid = ui.state()['session_id']
    before = ui.fetch('/api/v2/sessions/' + sid)
    assert before['status'] == 'created' and before['state']['cycle'] == 0
    if start:
        ui.click('#run-start')
        ui.wait('document.querySelector("#run-status").textContent==="已完成"', 60)
    ui.note('normal_import_and_create', session_id=sid, fixture=label, auto_started=False)
    return sid


def economic_config(name='G1.1 双边核验'):
    config = preset('synthetic', 2)
    config.update(name=name, protocol_version='continuous_v2.1')
    config['resource'].update(total_supply=20, public_pool=0)
    config['agents'][0].update(id='A', name='甲方精密制造企业', d=20, m=20, initial_quota=5,
                               a='12.00', b='3.00', h='0.00', B='500.00')
    config['agents'][1].update(id='B', name='乙方配额协作企业', d=20, m=0, initial_quota=15,
                               a='2.00', b='2.00', h='0.00', B='500.00')
    for a in config['agents']:
        a['policy'] = {'kind': 'scripted', 'actions': {}}
    config['run'].update(cycle_limit=10, interval_ms=0, retries=0, timeout_s=2, concurrency=2,
                         offer_ttl=1, max_chain_messages=8)
    return config


def cursor_fixture():
    config = economic_config('G1.1 中间事件共享游标与独立链')
    config['agents'][0]['policy']['actions'] = {
        '1': {'action':'offer','to_id':'B','direction':'buy','qty':2,'comp':'6.00','reason':'第一链：甲方购买配额'},
        '3': {'action':'accept','offer_from':'B','reason':'接受乙方反报价，等待共同引擎检查'},
        '4': {'action':'offer','to_id':'B','direction':'buy','qty':1,'comp':'3.00','reason':'第二条独立链'},
        '6': {'action':'offer','to_id':'B','direction':'buy','qty':1,'comp':'2.00','reason':'第三条链等待后过期'},
        '8': {'action':'offer','to_id':'B','direction':'buy','qty':1,'comp':'2.00','reason':'第四条独立链'},
    }
    config['agents'][1]['policy']['actions'] = {
        '2': {'action':'counter','offer_from':'A','direction':'sell','qty':2,'comp':'4.00','reason':'同一链修订补偿，资源方向不反转'},
        '5': {'action':'reject','offer_from':'A','reason':'主动拒绝第二链'},
        '9': {'action':'accept','offer_from':'A','reason':'接受第四链'},
    }
    return config


def saved_snapshot(data, seq):
    boundaries = [b for b in data['snapshots'] if b.get('event_seq', b.get('seq')) <= seq]
    assert boundaries, ('initial snapshot missing', seq)
    return max(boundaries, key=lambda b:b.get('event_seq', b.get('seq')))


BOUNDARY_DOM = r'''(() => {
  const read=(selector,attribute,pattern)=>[...document.querySelectorAll(selector)].map(e=>{
    const value=attribute?e.getAttribute(attribute):e.textContent;const match=(value||'').match(pattern);return match?Number(match[1]):null;
  }).filter(v=>v!==null);
  return {events:read('#event-list .event-seq',null,/#(\d+)/),
    chain:[...document.querySelectorAll('#negotiation-chain [data-event-seq]')].map(e=>Number(e.dataset.eventSeq)),
    points:read('.metric-chart .chart-point','aria-label',/事件\s*(\d+)/),
    relations:read('#relationship-graph path[role=button]','aria-label',/事件\s*(\d+)/),
    relation_cards:read('#graph-text button',null,/#(\d+)/),
    charts:document.querySelectorAll('.metric-chart svg').length,
    metrics:[...document.querySelectorAll('#metric-table tr')].map(r=>[...r.children].map(c=>c.textContent)),
    kpis:{shortage:document.querySelector('#kpi-shortage').textContent,gain:document.querySelector('#kpi-gain').textContent,trades:document.querySelector('#kpi-trades').textContent},
    detail:document.querySelector('#event-detail').innerText,state:window.NegoWorkbench.getState()};
})()'''


def assert_boundary(ui, data, seq, label):
    ui.wait('window.NegoWorkbench.getState().cursor===' + str(seq))
    ui.wait('(() => {const s=' + BOUNDARY_DOM + ';return s.charts===3&&[...s.events,...s.chain,...s.points,...s.relations,...s.relation_cards].every(x=>x<=' + str(seq) + ');})()')
    observed = ui.evaluate(BOUNDARY_DOM)
    assert observed['charts'] == 3
    for group in ('events','chain','points','relations','relation_cards'):
        assert all(value <= seq for value in observed[group]), (label, group, observed[group], seq)
    expected = saved_snapshot(data, seq)['metrics']
    assert observed['kpis'] == {'shortage':str(expected['summary']['shortage']),
                                'gain':str(expected['summary']['utility_gain']),
                                'trades':str(expected['summary']['trade_count'])}, (observed['kpis'], expected['summary'])
    table = observed['metrics'];headers = table[0][1:]
    fields = {'当前配额':'quota', '模型账单':'bill', '模型收益 U':'utility', '方案价值（模型效用 U）':'utility',
              '配额费用（模型账单）':'bill'}
    found = set()
    for row in table[1:]:
        if row[0] not in fields:continue
        key=fields[row[0]];found.add(key)
        for aid, actual in zip(headers,row[1:]):
            assert actual == str(expected['agents'][aid][key]), (seq, aid, key, actual, expected['agents'][aid][key])
    assert found == {'quota','bill','utility'}, found
    assert observed['state']['loaded_events'] <= 200 and observed['state'].get('loaded_chain',0) <= 100
    assert all(n <= 200 for n in observed['state']['loaded_points'].values())
    save(ui, label + '-dom.json', observed)
    ui.capture(label)
    ui.note('shared_cursor_all_panels', session_id=data['session']['id'], cursor=seq, label=label)
    return observed


def return_final(ui):
    if not ui.evaluate('document.querySelector("#return-live").disabled'):
        ui.click('#return-live')
    ui.wait('window.NegoWorkbench.getState().cursor===null')


def cursor_case(ui, data=None):
    if data is None:
        import_config(ui, cursor_fixture(), 'cursor-fixture')
        data=ui.export('json','cursor-run');ui.export('csv','cursor-metrics');ui.export('html','cursor-offline')
    required={'offer','counter','accepted','trade','rejected','expired'}
    assert required <= {e['type'] for e in data['events']}
    chosen={kind:next(e for e in data['events'] if e['type']==kind) for kind in ('offer','counter','accepted','trade')}
    ui.click('#replay-first')
    assert_boundary(ui,data,data.get('initial_seq',1),'cursor-initial')
    for kind,event in chosen.items():
        return_final(ui);ui.select_event(event)
        assert_boundary(ui,data,event['seq'],'cursor-'+kind)
    accepted=chosen['accepted'];trade=chosen['trade']
    assert saved_snapshot(data,accepted['seq'])['metrics']['summary']['trade_count'] == 0
    assert saved_snapshot(data,trade['seq'])['metrics']['summary']['trade_count'] == 1
    return_final(ui)
    ui.click('#relationship-graph path[role="button"]')
    ui.wait('[...document.querySelectorAll("#graph-text button")].filter(b=>b.textContent.includes("打开议价链")).length>=3')
    links=ui.evaluate('[...document.querySelectorAll("#graph-text button")].map(b=>b.textContent).filter(t=>t.includes("打开议价链"))')
    ids={e['payload']['negotiation_id'] for e in data['events'] if e['type']=='offer'}
    assert len(ids)>=3 and len(links)>=3,(ids,links)
    ui.capture('same-pair-separate-chains')
    ui.note('same_pair_separate_chains',chain_ids=sorted(ids),rendered_links=links)
    return_final(ui)
    early,later=chosen['offer']['seq'],chosen['accepted']['seq']
    # Deterministic transport fault injection delays one real GET response only.
    # Click existing rendered rows twice; production selection guards decide winner.
    code=r'''const early=EARLY,later=LATER;
const find=seq=>[...document.querySelectorAll('#event-list .event-row')].find(e=>e.querySelector('.event-seq').textContent.endsWith('#'+seq));
const a=find(early),b=find(later);if(!a||!b)throw Error('rapid selection rows missing');
const original=window.fetch;window.__g11DelayedSeen=false;
window.fetch=(url,...args)=>{const response=original(url,...args);if(String(url).includes('?at_seq='+early)){window.__g11DelayedSeen=true;return response.then(r=>new Promise(resolve=>setTimeout(()=>resolve(r),700)));}return response;};
a.click();setTimeout(()=>b.click(),15);
return new Promise(resolve=>setTimeout(()=>{window.fetch=original;resolve({delayed:window.__g11DelayedSeen,state:window.NegoWorkbench.getState()});},1100));'''.replace('EARLY',str(early)).replace('LATER',str(later))
    outcome=ui.evaluate(code)
    # Offline mode has no HTTP: the same rapid clicks still verify selection order.
    if not ui.evaluate('!!window.__NEGO_REPLAY__'):
        assert outcome['delayed'],outcome
    assert outcome['state']['cursor']==later,outcome
    assert_boundary(ui,data,later,'rapid-selection-late-response')
    ui.note('rapid_selection_fault_injection',**outcome)
    if not ui.evaluate('!!window.__NEGO_REPLAY__'):
        ui.click('#research-open');ui.wait('!document.querySelector("#research-export").disabled')
        ui.evaluate('window.__testExport=null;if(!window.__testOriginalBlobURL){window.__testOriginalBlobURL=URL.createObjectURL.bind(URL);URL.createObjectURL=(blob)=>{blob.text().then(text=>window.__testExport={text,type:blob.type});return window.__testOriginalBlobURL(blob)}};return true;')
        ui.click('#research-export');ui.wait('window.__testExport!==null')
        diagnostic=json.loads(ui.evaluate('window.__testExport.text'))
        expected=ui.fetch('/api/v2/sessions/'+data['session']['id']+'/diagnostics?at_seq='+str(later)+'&first=A&second=B')
        save(ui,'historical-research-export.json',diagnostic)
        save(ui,'historical-research-api.json',expected)
        # HTTP request IDs identify separate reads; the economic diagnostic must match.
        assert {k:v for k,v in diagnostic.items() if k!='request_id'}=={k:v for k,v in expected.items() if k!='request_id'} and diagnostic['cursor_seq']==later
        save(ui,'historical-research-reference.json',diagnostic)
        ui.capture('research-reference-at-shared-cursor')
        close(ui,'#research-dialog')
        ui.note('research_reference_normal_entry_matches_api',cursor=later)
    return {'session_id':data['session']['id'],'checked_cursors':[data.get('initial_seq',1)]+[e['seq'] for e in chosen.values()],
            'same_pair_chain_ids':sorted(ids),'late_response_guard':True,'physical_keyboard_verified':False}


def controls_case(ui):
    records=[]
    for count in (2,5,8):
        sid=ui.create_preset(count,policy='rule_concession')
        ui.click('#run-start');ui.wait('window.NegoWorkbench.getState().latest_cycle>=7',60)
        ui.click('#run-pause');ui.wait('document.querySelector("#run-status").textContent==="已暂停"')
        cycle=ui.state()['latest_cycle'];ui.click('#run-step')
        ui.wait(f'window.NegoWorkbench.getState().latest_cycle==={cycle+1} && document.querySelector("#run-status").textContent==="已暂停"')
        ui.capture(f'new-rule-{count}-paused-step')
        ui.click('#run-resume');ui.wait(f'window.NegoWorkbench.getState().latest_cycle>{cycle+1}')
        ui.click('#run-stop');ui.wait('document.querySelector("#run-status").textContent==="已结束"')
        export=ui.export('json',f'new-rule-{count}-run')
        assert export['session']['config']['protocol_version']=='continuous_v2.1'
        assert {a['policy']['kind'] for a in export['session']['config']['agents']}=={'rule_concession'}
        assert export['attempts']==[]
        records.append({'session_id':sid,'count':count,'paused_cycle':cycle,'step_cycle':cycle+1})
    return records


class FakeControl:
    def __init__(self):
        self.mode='success';self.requests=[];self.lock=threading.Lock()

    def snapshot(self):
        with self.lock:return deepcopy(self.requests)


@contextmanager
def gateway():
    control=FakeControl()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with control.lock:
                mode=control.mode;control.requests.append({'path':self.path,'body':body,'mode':mode,'at':time.time()})
            status={'401':401,'429':429,'wrong_model':404}.get(mode,200)
            if mode=='timeout':time.sleep(1.5)
            try:context=json.loads(body['messages'][-1]['content'])
            except (ValueError,TypeError):context={}
            if 'candidate_set' in context:
                rows=context['candidate_set']['candidates']
                selected=next((c for c in rows if c['action']['action']=='offer' and c['action'].get('qty')==2 and c['action'].get('to_id')=='B'),None)
                if context['view']['public']['cycle']>1 or selected is None:selected=next(c for c in rows if c['action']['action']=='pass')
                content={'candidate_id':'not-a-real-candidate' if mode=='hybrid_invalid' else selected['candidate_id'],'reason':'假网关按收到的本人候选选择，不访问对手私参'}
            elif 'view' in context:
                view=context['view'];aid=view['private']['id']
                content=({'action':'offer','to_id':'B','direction':'buy','qty':2,'comp':'1.11','reason':'纯模型夹具自主提出候选表外金额'}
                         if aid=='A' and view['public']['cycle']==1 else {'action':'pass','reason':'假网关主动等待'})
                if mode=='model_invalid':content={'action':'offer','to_id':'B','direction':'buy','qty':-1,'comp':'1.11','reason':'协议错误测试'}
            elif isinstance(context.get('messages'),list):
                ref=context['messages'][-1]['message_id']
                content={'summary':'访谈假网关已记录：使用单时段配额与模型账单口径',
                    'questions':['请核对当前草稿的需求来源。'],
                    'requirements':[{'requirement_id':'g11-ui-goal','kind':'goal','relation':'minimize_shortage','scope':'*','value':'减少生产目标缺口','unit':None,'visibility':'owner','source_kind':'customer_statement','source_ref':ref,'mapping_status':'supported','target_fields':[],'depends_on':[],'open_issues':[]}]}
            else:content={'action':'pass','reason':'connection test'}
            response={'choices':[{'message':{'content':'not JSON' if mode=='non_json' else json.dumps(content,ensure_ascii=False)}}]}
            if mode!='no_usage':
                response['usage']={'prompt_tokens':80,'completion_tokens':20,'total_tokens':100}
                response['cost']={'amount':'0.002','currency':'USD','source':'local-ui-fixture-invoice','version':'g11-ui-1'}
            if status!=200:response={'error':{'message':'local fake gateway '+mode}}
            raw=json.dumps(response,ensure_ascii=False).encode('utf-8')
            try:
                self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
    worker=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.05},daemon=True);worker.start()
    try:yield control,f'http://127.0.0.1:{server.server_port}/v1'
    finally:server.shutdown();worker.join(timeout=3);server.server_close()


def create_connection(ui,control,url,name):
    close(ui,'#scenario-dialog');close(ui,'#intake-dialog')
    ui.click('#connections-open');ui.click('#connection-new')
    before=len(control.snapshot())
    for key,value in [('name',name),('base-url',url),('model',name),('max-calls',100),('timeout',1),('retries',0),('max-output',1024),('concurrency',2),('price-input','1.00'),('price-output','2.00'),('price-currency','USD'),('price-version','g11-ui-1')]:
        ui.fill('#connection-'+key,value)
    ui.checked('#connection-fake',True);ui.checked('#connection-live',False)
    ui.click('#connection-save');ui.wait('document.querySelector("#connection-result").textContent.includes("没有发送请求")')
    assert len(control.snapshot())==before,'Saving connection sent HTTP'
    rows=ui.fetch('/api/v2/connections')['connections'];connection=next(c for c in reversed(rows) if c['name']==name)
    assert connection['remaining_calls']==100
    ui.note('connection_save_zero_http',connection_id=connection['connection_id'],request_count=before)
    return connection


def connection_tests(ui,control,connection):
    cid=connection['connection_id'];outcomes=[]
    for mode in ('success','401','429','wrong_model','no_usage','non_json','timeout'):
        control.mode=mode;before=len(control.snapshot())
        ui.click('#connection-test')
        end=time.monotonic()+15
        while len(control.snapshot())==before and time.monotonic()<end:time.sleep(.05)
        assert len(control.snapshot())==before+1,(mode,before,len(control.snapshot()))
        ui.wait('!document.querySelector("#connection-test").disabled',20)
        current=next(c for c in ui.fetch('/api/v2/connections')['connections'] if c['connection_id']==cid)
        passed=current['last_test']['passed'];assert passed==(mode in ('success','no_usage')),(mode,current)
        attempts=ui.fetch('/api/v2/connections/'+cid+'/calls')['attempts']
        assert all(a['owner_kind']=='connection_test' for a in attempts)
        outcomes.append({'mode':mode,'passed':passed,'attempt':attempts[-1]})
        ui.note('explicit_connection_test',mode=mode,passed=passed,actual_http_count=len(control.snapshot()))
    control.mode='success';ui.click('#connection-ledger');ui.wait('document.querySelector("#connection-test-result").textContent.includes("connection_test")')
    ui.capture('connection-test-ownership-and-costs')
    save(ui,'connection-test-outcomes.json',outcomes)
    close(ui,'#connections-dialog')
    return outcomes


def model_run(ui,control,connection,kind,invalid=False):
    config=economic_config('G1.1 '+kind+('失败路径' if invalid else '真实HTTP假网关'))
    config['run'].update(cycle_limit=1 if invalid else 2,timeout_s=2)
    config['agents'][0]['policy']={'kind':kind,'connection_id':connection['connection_id'],'connection_version':connection['connection_version']}
    config['agents'][1]['policy']['actions']={'2':{'action':'accept','offer_from':'A','reason':'正常协议接受'}}
    control.mode=(kind+'_invalid') if invalid else 'success'
    before=len(control.snapshot());sid=import_config(ui,config,kind+('-invalid' if invalid else '-success'))
    data=ui.export('json',kind+('-invalid' if invalid else '-success')+'-run')
    ui.export('html',kind+('-invalid' if invalid else '-success')+'-offline')
    assert len(control.snapshot())>before and data['attempts']
    trades=[e for e in data['events'] if e['type']=='trade']
    if invalid:
        assert not trades and data['session']['state']['trade_count']==0
        assert data['snapshots'][0]['state']['accounts']==data['session']['state']['accounts']
    else:
        assert len(trades)==1,(kind,data['session']['state'],[e for e in data['events'] if e['type']=='blocked'])
        if kind=='hybrid':
            audit=next(e['payload']['candidate_audit'] for e in data['events'] if e['type']=='reply_received' and e['actor_id']=='A')
            selected=next(c for c in audit['candidates'] if c['candidate_id']==audit['candidate_id'])
            assert not audit['fallback'] and audit['selection_status']=='selected'
            assert (trades[0]['payload']['qty'],trades[0]['payload']['comp'])==(selected['action']['qty'],selected['action']['comp'])
        else:
            sent=control.snapshot()[before:]
            view=next(json.loads(r['body']['messages'][-1]['content'])['view'] for r in sent)
            offered=next(e['payload'] for e in data['events'] if e['type']=='offer')
            assert offered['comp']=='1.11'
            table=candidates(view)['candidates']
            assert not any(c['action'].get('qty')==2 and c['action'].get('comp')=='1.11' for c in table),'fixture must be outside candidate table'
    ui.capture(kind+('-invalid' if invalid else '-settled'))
    ui.note('actual_http_model_journey',session_id=sid,kind=kind,invalid=invalid,trade_count=len(trades))
    return sid


def intake_case(ui,control,url):
    connection=create_connection(ui,control,url,'g11-ui-intake-connection')
    close(ui,'#connections-dialog');ui.click('#new-scenario');ui.click('#intake-open')
    ui.wait('!document.querySelector("#intake-send").disabled')
    ui.fill('#intake-connection',connection['connection_id'],'change');ui.checked('#intake-use-model',True)
    control.mode='success';before=len(control.snapshot())
    ui.fill('#intake-input','使用当前单时段配额模型进行演练；目标为减少企业的生产目标配额缺口。')
    ui.click('#intake-send');ui.wait('!document.querySelector("#intake-send").disabled',30)
    assert len(control.snapshot())==before+1
    assert '访谈假网关已记录' in ui.evaluate('document.querySelector("#intake-summary").value')
    ui.click('#intake-calls');ui.wait('document.querySelector("#calls-table").textContent.includes("访谈")')
    ui.capture('intake-explicit-connection-and-cost-owner')
    calls=ui.fetch('/api/v2/connections/'+connection['connection_id']+'/calls')['attempts']
    assert len(calls)==1 and calls[0]['owner_kind']=='intake'
    ui.note('intake_connection_selected',connection_id=connection['connection_id'],connection_version=connection['connection_version'],call_id=calls[0]['call_attempt_id'])
    close(ui,'#calls-dialog');close(ui,'#intake-dialog');close(ui,'#scenario-dialog')
    return connection['connection_id']


def comparison_case(ui,control,connection):
    close(ui,'#connections-dialog');close(ui,'#scenario-dialog');close(ui,'#intake-dialog')
    if not ui.state().get('session_id'):
        import_config(ui,economic_config('G1.1 对照基础场景'),'comparison-base',start=False)
    before=len(control.snapshot());ui.click('#nav-experiments')
    ui.fill('#comparison-source','session','change');ui.fill('#comparison-connection',connection['connection_id'],'change')
    ui.fill('#comparison-cycles',2);ui.fill('#comparison-order',0);ui.click('#comparison-prepare')
    ui.wait('document.querySelectorAll(".comparison-condition").length===3')
    assert len(control.snapshot())==before,'Comparison preview sent HTTP'
    buttons=ui.evaluate('[...document.querySelectorAll("[data-create-condition]")].map(b=>b.dataset.createCondition)')
    assert len(buttons)==3
    for cid in buttons:
        ui.click('[data-create-condition="'+cid+'"]')
        ui.wait('!!document.querySelector(' + json.dumps('.comparison-session[data-condition="'+cid+'"]') + ').value')
    ids=ui.evaluate('[...document.querySelectorAll(".comparison-session")].map(s=>s.value)')
    assert len(set(ids))==3 and len(control.snapshot())==before
    for sid in ids:
        snapshot=ui.fetch('/api/v2/sessions/'+sid)
        assert snapshot['status']=='created' and snapshot['state']['cycle']==0
        assert ui.fetch('/api/v2/sessions/'+sid+'/calls')['summary']['attempts']==0
    ui.capture('three-conditions-created-not-started')
    ui.click('#comparison-report')
    ui.wait('!document.querySelector("#comparison-export-report").disabled')
    ui.note('comparison_preview_create_no_http',session_ids=ids,http_requests=before)
    ui.wait('document.querySelector("#comparison-study-result").textContent.includes("尚未形成完整可比")')
    control.mode='success'
    for cid,sid in zip(buttons,ids):
        ui.evaluate('const selector=document.querySelector('+json.dumps('.comparison-session[data-condition="'+cid+'"]')+');selector.closest(".comparison-condition").querySelector("button.quiet").click();return true;')
        ui.wait('window.NegoWorkbench.getState().session_id==='+json.dumps(sid))
        ui.click('#run-start');ui.wait('document.querySelector("#run-status").textContent==="已完成"',60)
        data=ui.export('json','comparison-'+sid)
        ui.export('csv','comparison-'+sid)
        assert data['session']['state']['cycle']==2
        is_rule=all(a['policy']['kind']=='rule_concession' for a in data['session']['config']['agents'])
        assert (len(data['attempts'])==0) if is_rule else (len(data['attempts'])>0)
        ui.click('#nav-experiments')
    ui.click('#comparison-report')
    ui.wait('document.querySelector("#comparison-study-result").textContent.includes("三种实际场次均与已保存条件匹配")')
    ui.evaluate('window.__testExport=null;return true;')
    ui.click('#comparison-export-report');ui.wait('window.__testExport!==null')
    report=json.loads(ui.evaluate('window.__testExport.text'))
    assert report['valid_three_strategy_comparison'] and report['expected_runs']==3 and report['complete_observation_runs']==3
    assert report['missing_runs']==0 and report['mismatched_runs']==0
    save(ui,'three-strategy-report.json',report)
    ui.capture('three-strategies-completed-and-compared')
    ui.fill('.comparison-session', '', 'change');ui.click('#comparison-report')
    ui.wait('document.querySelector("#comparison-study-result").textContent.includes("缺失 1 场")')
    ui.capture('missing-condition-is-retained')
    ui.note('three_strategy_normal_entry_complete',session_ids=ids,missing_condition_check=True)
    return ids


def exercise(ui,args):
    ready(ui)
    result={'case':args.case,'method':'actual_Go_WebView_project_acceptance_bridge',
            'physical_keyboard_verified':False,'human_visual_review_verified':False,
            'unverified':['native_Tab_Enter_requires_independent_check','screenshot_layout_requires_visual_review','external_novices','real_model_service','real_business']}
    if args.case=='replay':
        data=json.loads(RuntimePaths.create(runtime=args.runtime_root).checked(args.expected).read_text(encoding='utf-8'))
        result['cursor']=cursor_case(ui,data)
    else:
        if args.case in ('all','cursor'):result['cursor']=cursor_case(ui)
        if args.case in ('all','controls'):result['controls']=controls_case(ui)
        if args.case in ('all','models','comparison'):
            # RuntimePaths has already been activated by run() before this point.
            with gateway() as (control,url):
                try:
                    connection=create_connection(ui,control,url,'g11-ui-model-connection')
                    if args.case in ('all','models'):
                        result['connection_tests']=connection_tests(ui,control,connection)
                        result['models']={}
                        for kind in ('hybrid','model'):
                            result['models'][kind]=model_run(ui,control,connection,kind)
                            result['models'][kind+'_invalid']=model_run(ui,control,connection,kind,True)
                        result['intake_connection']=intake_case(ui,control,url)
                    else:close(ui,'#connections-dialog')
                    if args.case in ('all','comparison'):result['comparison']=comparison_case(ui,control,connection)
                finally:save(ui,'fake-http-requests.json',control.snapshot())
    errors=ui.evaluate('window.__g11Errors');result['javascript_errors']=errors
    assert not errors,errors
    save(ui,'g11-acceptance-result.json',result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True);parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--case',choices=('all','cursor','controls','models','comparison','replay'),default='all')
    parser.add_argument('--replay');parser.add_argument('--expected')
    args=parser.parse_args()
    if args.case=='replay' and not (args.replay and args.expected):parser.error('replay requires --replay HTML and --expected JSON')
    # The existing runner verifies the executable, RuntimePaths, WebView profile,
    # owned process identities and cleanup and writes report.json on any failure.
    print(json.dumps(run(args,lambda ui:exercise(ui,args)),ensure_ascii=False,indent=2))
