"""Actual desktop DOM model/intake journeys against a newly created loopback fake gateway."""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from ui_native_acceptance import run


class FakeControl:
    def __init__(self):
        self.mode='success_unknown'
        self.lock=threading.Lock()
        self.requests=[]
        self.arrived=threading.Event()

    def set(self,mode):
        with self.lock:
            self.mode=mode
            self.arrived.clear()
            return len(self.requests)


@contextmanager
def gateway():
    control=FakeControl()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with control.lock:
                mode=control.mode
                control.requests.append({'path':self.path,'model':body.get('model'),'mode':mode,'timestamp':time.time()})
                control.arrived.set()
            if mode in ('timeout','intake_timeout'):
                time.sleep(.4 if mode=='timeout' else 11)
            elif mode=='cancel':
                time.sleep(5)
            authorized=json.loads(body['messages'][-1]['content'])
            if 'view' in authorized:
                content={'action':'pass','reason':'假网关固定等待，不发生交易'}
            else:
                ref=authorized['messages'][-1]['message_id']
                content={'summary':'已记录：采用配额与模型账单口径的合成场景',
                         'questions':['请核对交付时段和参数来源。','预算是否是模型总账单上限？'],
                         'requirements':[{'requirement_id':'fake-goal','kind':'goal','relation':'minimize_shortage',
                                          'scope':'*','value':'减少保产缺口','unit':None,'visibility':'owner',
                                          'source_kind':'customer_statement','source_ref':ref,'mapping_status':'supported',
                                          'target_fields':[],'depends_on':[],'open_issues':[]}]}
            text='invalid structured output' if mode in ('parse','intake_parse') else json.dumps(content,ensure_ascii=False)
            payload={'choices':[{'message':{'content':text}}],
                     'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}}
            if mode in ('success_confirmed','intake_success'):
                payload['cost']={'amount':'0.003','currency':'USD','source':'local-fake-invoice','version':'fixture-1'}
            raw=json.dumps(payload,ensure_ascii=False).encode()
            try:
                self.send_response(200);self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                pass

        def log_message(self,*args):
            pass

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    listener=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02})
    listener.start()
    try:
        yield control,f'http://127.0.0.1:{server.server_port}/v1'
    finally:
        server.shutdown();listener.join(timeout=3);server.server_close()


def exercise(ui,control,url):
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("已连接")')
    ui.evaluate('window.__modelUIErrors=[];window.addEventListener("error",e=>window.__modelUIErrors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__modelUIErrors.push(String(e.reason)));return true;')
    result={'negotiation':{},'intake':{},'all_mutations':'normal rendered DOM controls; fetch used for read-only verification'}
    connected=False

    def close_dialog(selector):
        if ui.evaluate('document.querySelector('+json.dumps(selector)+').open'):
            ui.click(selector+' .dialog-header button')

    def prepare(count=2):
        close_dialog('#calls-dialog');close_dialog('#intake-dialog')
        if not ui.evaluate('document.querySelector("#scenario-dialog").open'):
            ui.click('#new-scenario')
        ui.fill('#preset-count',count,'change');ui.click('#preset-load')
        ui.wait(f'document.querySelectorAll("#config-agents tbody tr").length==={count}')

    def connect():
        nonlocal connected
        ui.fill('#config-policy','model','change')
        ui.fill('#model-base-url',url);ui.fill('#model-id','g1-ui-fake-model');ui.fill('#model-max-calls',100)
        ui.checked('#model-live-enabled',False);ui.checked('#model-fake-gateway',True)
        ui.click('#model-connect')
        ui.wait('document.querySelector("#model-connection-status").textContent.includes("本次连接已保存")')
        assert ui.evaluate('document.querySelector("#model-key").value')==''
        connected=True

    def create_model(name,limit=1,timeout=.08):
        prepare()
        if not connected:
            connect()
        ui.fill('#config-policy','model','change')
        ui.fill('#config-name',name);ui.fill('#config-cycle-limit',limit);ui.fill('#config-interval',0)
        ui.click('#config-to-json')
        config=json.loads(ui.evaluate('document.querySelector("#config-json").value'))
        config['run'].update(timeout_s=timeout,retries=0,concurrency=2)
        ui.fill('#config-json',json.dumps(config,ensure_ascii=False));ui.click('#config-from-json')
        previous=ui.state().get('session_id')
        ui.click('#config-validate');ui.click('#config-create')
        ui.wait('window.NegoWorkbench.getState().session_id && window.NegoWorkbench.getState().session_id!=='+json.dumps(previous))
        sid=ui.state()['session_id']
        ui.note('model_scene_created_via_form',session_id=sid,scenario=name)
        return sid

    def fees(label,owner_kind='negotiation',check_owner=False):
        ui.click('#calls-open' if owner_kind=='negotiation' else '#intake-calls')
        ui.wait('document.querySelector("#calls-dialog").open && !!document.querySelector("#calls-table table")')
        text=ui.evaluate('document.querySelector("#calls-dialog").innerText')
        ui.capture(label)
        ui.note('fee_panel',owner_kind=owner_kind,text=text)
        if check_owner and owner_kind=='negotiation':
            sid=ui.state()['session_id']
            scoped=ui.fetch('/api/v2/sessions/'+sid+'/calls?owner_id=A')
            ui.fill('#calls-owner','A','change')
            count=len(scoped['attempts'])
            ui.wait(f'document.querySelectorAll("#calls-table tbody tr").length==={count} && document.querySelector("#calls-summary").textContent.includes("当前汇总范围")')
            summary_text=ui.evaluate('document.querySelector("#calls-summary").innerText')
            coverage=f"{scoped['summary']['known_attempts']} / {scoped['summary']['attempts']}"
            assert coverage in summary_text,(coverage,summary_text)
            assert all(a['owner_id']=='A' for a in scoped['attempts'])
            if scoped['summary'].get('currencies',{}).get('USD',{}).get('confirmed')=='0.003':
                assert '0.003' in summary_text and '0.006' not in summary_text
            ui.capture(label+'-agent-A')
            ui.note('fee_owner_scope_verified',session_id=sid,owner='A',summary=scoped['summary'],visible_summary=summary_text)
        close_dialog('#calls-dialog')
        return text

    for mode in ('success_unknown','success_confirmed','parse','timeout'):
        control.set(mode)
        sid=create_model('假网关 '+mode)
        initial=ui.fetch('/api/v2/sessions/'+sid)
        ui.click('#run-start')
        ui.wait('document.querySelector("#run-status").textContent==="已完成"',25)
        current=ui.fetch('/api/v2/sessions/'+sid)
        calls=ui.fetch('/api/v2/sessions/'+sid+'/calls')
        assert current['state']['accounts']==initial['state']['accounts']
        assert current['metrics']['agents']==initial['metrics']['agents']
        assert len(calls['attempts'])==2
        rows=calls['attempts']
        expected={'success_unknown':('success',None,'unknown'),'success_confirmed':('success',None,'confirmed'),
                  'parse':('failed','parse_error','unknown'),'timeout':('failed','request_timeout','unknown')}[mode]
        assert all((a['result'],a['code'],a['cost_status'])==expected for a in rows),(mode,rows)
        text=fees('negotiation-'+mode+'-fees',check_owner=True)
        assert ('已确认' if mode=='success_confirmed' else '未知') in text
        data=ui.export('json','negotiation-'+mode)
        result['negotiation'][mode]={'session_id':sid,'call_count':len(rows),'expected':expected,'ledger_unchanged':True}
        ui.note('model_case_passed',session_id=sid,mode=mode,attempt_ids=[r['call_attempt_id'] for r in rows])

    control.set('cancel')
    sid=create_model('假网关 cancel',limit='',timeout=10)
    initial=ui.fetch('/api/v2/sessions/'+sid)
    ui.click('#run-start')
    assert control.arrived.wait(5)
    ui.click('#run-stop');ui.wait('document.querySelector("#run-status").textContent==="已结束"')
    end=time.monotonic()+6
    while time.monotonic()<end:
        calls=ui.fetch('/api/v2/sessions/'+sid+'/calls')
        if calls['attempts'] and all(a.get('ended_at') for a in calls['attempts']):
            break
        time.sleep(.1)
    assert calls['attempts'] and all(a['result']=='cancelled' for a in calls['attempts']),calls
    final=ui.fetch('/api/v2/sessions/'+sid)
    assert final['state']['cycle']==0 and final['state']['accounts']==initial['state']['accounts']
    fees('negotiation-cancelled-attempts',check_owner=True)
    ui.export('json','negotiation-cancelled')
    result['negotiation']['cancel']={'session_id':sid,'attempts':len(calls['attempts']),'committed_cycle':0,'ledger_unchanged':True}

    prepare(5);ui.fill('#config-policy','rule','change')
    ui.click('#intake-open')
    ui.wait('!document.querySelector("#intake-confirm").disabled')
    ui.checked('#intake-use-model',True)

    def draft_id():
        return ui.evaluate('document.querySelector("#intake-meta").textContent').split(' · ')[0].replace('档案 ','').strip()

    iid=draft_id()
    control.set('intake_success')
    ui.fill('#intake-input','配额为合成单位，slot_1交付，目标减少保产缺口，预算采用模型总账单。')
    ui.click('#intake-send')
    ui.wait('document.querySelector("#intake-summary").value.includes("已记录") && !document.querySelector("#intake-send").disabled',20)
    draft=ui.fetch('/api/v2/intakes/'+iid)
    assert draft['last_error'] is None and 1<=len(draft['questions'])<=3 and draft['confirmation'] is None
    text=fees('intake-success-separate-fees','intake')
    assert '访谈' in text and '已确认' in text
    ui.click('#intake-confirm');ui.wait('document.querySelector("#intake-confirmation").textContent.includes("已确认修订")')
    ui.capture('intake-model-success-confirmed')
    confirmed=ui.fetch('/api/v2/intakes/'+iid)
    # A normal form change invalidates the previously confirmed version.
    changed=json.loads(ui.evaluate('document.querySelector("#intake-candidate").value'))
    changed['resource']['unit']='修订配额单位'
    ui.fill('#intake-candidate',json.dumps(changed,ensure_ascii=False))
    assert ui.evaluate('document.querySelector("#intake-generate").disabled')
    ui.click('#intake-save');ui.wait('document.querySelector("#intake-confirmation").textContent.includes("尚未确认")')
    changed_draft=ui.fetch('/api/v2/intakes/'+iid)
    assert changed_draft['confirmation'] is None and changed_draft['revision']>confirmed['revision']
    ui.capture('intake-unit-change-invalidates-confirmation')
    ui.note('unit_revision_requires_new_confirmation',intake_id=iid,old_revision=confirmed['revision'],new_revision=changed_draft['revision'])
    result['intake']['success']={'intake_id':iid,'confirmed_revision':confirmed['revision'],'changed_revision':changed_draft['revision']}

    for mode in ('intake_parse','intake_timeout'):
        control.set(mode)
        ui.fill('#intake-input','即使'+mode+'也保留本条客户说明。')
        ui.click('#intake-send')
        ui.note('waiting_fake_intake_response',mode=mode)
        ui.wait('!document.querySelector("#intake-send").disabled && document.querySelector("#intake-diagnostics").textContent.includes("模型提取未完成")',35)
        draft=ui.fetch('/api/v2/intakes/'+iid)
        code='parse_error' if mode=='intake_parse' else 'request_timeout'
        assert draft['last_error']['code']==code,draft['last_error']
        assert mode in draft['messages'][-1]['text']
        ui.capture(mode+'-draft-preserved')
        fees(mode+'-fees','intake')
        # Saved draft remains editable through the form after model failure.
        ui.fill('#intake-summary','失败后通过表单继续：'+mode)
        ui.click('#intake-save');ui.wait('document.querySelector("#intake-summary").value.includes("失败后通过表单继续")')
        after=ui.fetch('/api/v2/intakes/'+iid)
        assert after['last_error'] is None
        result['intake'][mode]={'intake_id':iid,'code':code,'preserved_message':draft['messages'][-1]['message_id'],'form_continue_revision':after['revision']}

    # New draft using the visible original cut85 preset: hard 18 each totals90.
    close_dialog('#intake-dialog');prepare(5);ui.fill('#config-policy','rule','change');ui.click('#intake-open')
    previous_iid=draft_id()
    ui.click('#intake-new')
    ui.wait('!document.querySelector("#intake-meta").textContent.includes('+json.dumps(previous_iid)+')')
    ui.wait('!document.querySelector("#intake-save").disabled')
    hard_iid=draft_id()
    ui.checked('#intake-use-model',False)
    ui.fill('#intake-input','五家企业硬最低配额各18，任何补偿下都不得降低，供给85。')
    ui.click('#intake-send');ui.wait('!document.querySelector("#intake-send").disabled && document.querySelector("#intake-messages").textContent.includes("五家企业硬最低配额各18")')
    draft=ui.fetch('/api/v2/intakes/'+hard_iid)
    ref=draft['messages'][-1]['message_id'];unit=draft['candidate']['resource']['unit']
    requirements=[{'requirement_id':'hard-'+aid,'kind':'hard_constraint','relation':'minimum_quota','scope':aid,
                   'value':18,'unit':unit,'time_window':'slot_1','visibility':'owner','source_kind':'customer_statement',
                   'source_ref':ref,'mapping_status':'unsupported','target_fields':[],'depends_on':[],'open_issues':[]} for aid in 'ABCDE']
    ui.fill('#intake-requirements',json.dumps(requirements,ensure_ascii=False));ui.click('#intake-save')
    ui.wait('document.querySelector("#intake-diagnostics").textContent.includes("hard_minimum_conflict")')
    ui.click('#intake-confirm');ui.wait('!document.querySelector("#intake-generate").disabled')
    ui.click('#intake-generate')
    ui.wait('document.querySelector("#notice").textContent.includes("未解决")||document.querySelector("#notice").textContent.includes("未支持")')
    assert ui.evaluate('document.querySelector("#intake-dialog").open')
    hard=ui.fetch('/api/v2/intakes/'+hard_iid)
    conflict=next(d for d in hard['diagnostics'] if d['code']=='hard_minimum_conflict')
    assert conflict['minimum_deficit']=='5' and hard['confirmation']
    ui.capture('hard90-supply85-confirmed-but-blocked')
    ui.note('hard_constraint_blocks_scene',intake_id=hard_iid,minimum_deficit='5')
    result['intake']['hard_conflict']={'intake_id':hard_iid,'minimum_deficit':'5','confirmed_but_not_generated':True}
    calls=ui.fetch('/api/v2/intakes/'+iid+'/calls')
    assert all(row['owner_kind']=='intake' and row['owner_id']==iid and row['agent_id'] is None for row in calls['attempts'])
    result['intake']['attempt_summary']=calls['summary']
    errors=ui.evaluate('window.__modelUIErrors||[]')
    assert not errors,errors
    result['javascript_errors']=errors
    (ui.evidence/'model-intake-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True);parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--replay')
    parser.add_argument('--estimated-only',action='store_true',help='Requires a build with the rendered pricing fields')
    args=parser.parse_args()
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    with gateway() as (control,url):
        try:
            report=run(args,exercise_fn=lambda ui:estimated_exercise(ui,control,url) if args.estimated_only else exercise(ui,control,url))
        finally:
            from runtime_paths import RuntimePaths
            evidence=RuntimePaths.create().checked(args.evidence_dir)
            if evidence.is_dir():
                (evidence/'fake-gateway-requests.json').write_text(json.dumps(control.requests,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False,indent=2))


def estimated_exercise(ui,control,url):
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("已连接")')
    control.set('success_unknown')
    if not ui.evaluate('document.querySelector("#scenario-dialog").open'):
        ui.click('#new-scenario')
    ui.fill('#preset-count',2,'change');ui.click('#preset-load')
    ui.wait('document.querySelectorAll("#config-agents tbody tr").length===2')
    ui.fill('#config-policy','model','change')
    ui.fill('#model-base-url',url);ui.fill('#model-id','g1-ui-estimated-model');ui.fill('#model-max-calls',10)
    ui.checked('#model-live-enabled',False);ui.checked('#model-fake-gateway',True)
    ui.wait('!!document.querySelector("#model-pricing")')
    ui.fill('#model-pricing',json.dumps({'input_per_million':'2','output_per_million':'4'}))
    ui.fill('#model-price-currency','USD');ui.fill('#model-price-version','fake-price-table-v1')
    ui.click('#model-connect')
    ui.wait('document.querySelector("#model-connection-status").textContent.includes("本次连接已保存")')
    ui.fill('#config-name','假网关按界面价格估算费用');ui.fill('#config-cycle-limit',1);ui.fill('#config-interval',0)
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('!!window.NegoWorkbench.getState().session_id')
    sid=ui.state()['session_id'];ui.click('#run-start')
    ui.wait('document.querySelector("#run-status").textContent==="已完成"')
    calls=ui.fetch('/api/v2/sessions/'+sid+'/calls')
    assert len(calls['attempts'])==2 and all(a['cost_status']=='estimated' and a['amount']=='0.00028' for a in calls['attempts']),calls
    assert calls['summary']['currencies']['USD']=={'confirmed':'0','estimated':'0.00056'}
    ui.click('#calls-open');ui.wait('document.querySelector("#calls-dialog").open')
    text=ui.evaluate('document.querySelector("#calls-dialog").innerText')
    assert '0.00056' in text and '估算' in text
    ui.capture('estimated-fee-whole-session')
    ui.fill('#calls-owner','A','change')
    ui.wait('document.querySelectorAll("#calls-table tbody tr").length===1 && document.querySelector("#calls-summary").textContent.includes("0.00028")')
    text_a=ui.evaluate('document.querySelector("#calls-dialog").innerText')
    assert '0.00028' in text_a
    assert '0.00056' not in ui.evaluate('document.querySelector("#calls-summary").textContent')
    ui.capture('estimated-fee-agent-A')
    ui.click('#calls-dialog .dialog-header button')
    data=ui.export('json','estimated-run')
    ui.note('estimated_pricing_from_normal_connection_form',session_id=sid,summary=calls['summary'],agent='A',agent_amount='0.00028')
    return {'session_id':sid,'pricing_source':'normal rendered pricing/currency/version fields','attempts':2,
            'all_estimated':'0.00056','currency':'USD','agent_A_estimated':'0.00028','whole_and_agent_panels_verified':True}


if __name__=='__main__':
    main()
