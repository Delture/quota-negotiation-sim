"""Two real desktop launches exercise G1.2 API-key connection controls.

Uses the project's native acceptance bridge, no separately launched browser.
The loopback service is fake_gateway=false/auth_mode=api_key. It retains only
request counts, model/token limits and Boolean credential-match results, never
the synthetic secret. Product changes use UI controls; HTTP fetch is read-only.
"""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run


class Fixture:
    def __init__(self):
        self.key=uuid4().hex+uuid4().hex
        self.rotated_key=uuid4().hex+uuid4().hex
        self.header=uuid4().hex+uuid4().hex
        self.mode='success'
        self.rows=[]
        self.lock=threading.Lock()
        self.arrived=threading.Event()
        self.release=threading.Event()

    def snapshot(self):
        with self.lock:return deepcopy(self.rows)


@contextmanager
def gateway():
    control=Fixture()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with control.lock:
                mode=control.mode
                credential=self.headers.get('Authorization')
                control.rows.append({'method':'POST','path':self.path,'model':body.get('model'),
                                     'max_tokens':body.get('max_tokens'),'mode':mode,
                                     'key_matches':credential in ('Bearer '+control.key,'Bearer '+control.rotated_key),
                                     'key_generation':'rotated' if credential=='Bearer '+control.rotated_key else 'initial' if credential=='Bearer '+control.key else 'unknown',
                                     'header_matches':self.headers.get('X-G12-Secret')==control.header,
                                     'header_present':'X-G12-Secret' in self.headers})
            control.arrived.set()
            if mode=='held' and not control.release.wait(20):
                mode='503'
            status=int(mode) if mode.isdigit() else 200
            if mode=='redirect':status=307 if self.path=='/v1/chat/completions' else 418
            payload={'choices':[{'message':{'content':json.dumps({'action':'pass','reason':'connection test'})}}],
                     'usage':{'prompt_tokens':8,'completion_tokens':6,'total_tokens':14}}
            if mode=='missing_usage':payload.pop('usage')
            if mode=='missing_text':payload['choices']=[]
            if mode=='bad_action':payload['choices'][0]['message']['content']='{"action":"offer"}'
            if mode=='timeout':time.sleep(.4)
            raw=b'<html>fixture non-JSON</html>' if mode=='non_json' else json.dumps(payload).encode()
            try:
                self.send_response(status)
                if status==307:self.send_header('Location','/must-not-follow')
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw)))
                self.end_headers();self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        def do_GET(self):
            # A wrong 307 implementation may switch method; count that too.
            with control.lock:
                control.rows.append({'method':'GET','path':self.path,'mode':'unexpected_follow',
                                     'key_matches':False,'header_present':'X-G12-Secret' in self.headers})
            self.send_response(418);self.send_header('Content-Length','0');self.end_headers()
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True)
    thread.start()
    try:yield control,f'http://127.0.0.1:{server.server_port}/v1'
    finally:control.release.set();server.shutdown();thread.join(2);server.server_close()


def save(ui,name,data):
    (ui.evidence/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def scan_secrets(runtime,evidence,secrets):
    """Scan every readable browser/profile/evidence file without retaining secrets.

    The embedded runtime package is already bound by the native launch report's
    runtime hash and checked on extraction. Browser data is never excluded.
    File-read/enumeration failures remain explicit unmet scan coverage.
    """
    import os
    workspace=RuntimePaths.create().workspace
    needles=tuple({secret.encode(encoding) for secret in secrets for encoding in ('utf-8','utf-16-le','utf-16-be')})
    overlap=max(map(len,needles))-1
    report={'files_checked':0,'bytes_checked':0,'encodings':['utf-8','utf-16-le','utf-16-be'],
            'browser_storage_included':True,'unreadable':[],'matches':[],'excluded':[],
            'method':'streaming_exact_synthetic_secrets_with_chunk_overlap'}
    for folder in (Path(runtime),Path(evidence)):
        def onerror(error):
            report['unreadable'].append({'path':str(error.filename),'operation':'enumerate','error_type':type(error).__name__})
        for directory,subdirs,files in os.walk(folder,onerror=onerror,followlinks=False):
            directory=Path(directory)
            if directory==Path(runtime) and 'runtime' in subdirs:
                subdirs.remove('runtime')
                report['excluded'].append({'path':str(directory/'runtime'),'reason':'verified_embedded_runtime_payload; not browser storage'})
            for name in tuple(subdirs):
                child=directory/name
                if child.is_symlink() or child.is_junction():
                    subdirs.remove(name)
                    report['unreadable'].append({'path':str(child),'operation':'enumerate','error_type':'linked_directory_not_scanned'})
            for name in files:
                file=directory/name
                try:
                    if not file.resolve().is_relative_to(workspace):
                        report['unreadable'].append({'path':str(file),'operation':'read','error_type':'path_outside_workspace'})
                        continue
                    found=False;tail=b'';read=0
                    with file.open('rb') as stream:
                        while chunk:=stream.read(1024*1024):
                            read+=len(chunk);window=tail+chunk
                            found=found or any(needle in window for needle in needles)
                            tail=window[-overlap:]
                    report['files_checked']+=1;report['bytes_checked']+=read
                    if found:report['matches'].append({'path':str(file),'reason':'synthetic_secret_found'})
                except OSError as error:
                    report['unreadable'].append({'path':str(file),'operation':'read','error_type':type(error).__name__})
    report['passed']=not report['unreadable'] and not report['matches']
    return report


def ready(ui):
    ui.wait('!!window.NegoWorkbench && document.readyState==="complete"')
    ui.evaluate('''window.__g12Errors=[];window.addEventListener('error',e=>window.__g12Errors.push(e.message));
      window.addEventListener('unhandledrejection',e=>window.__g12Errors.push(String(e.reason)));
      window.__g12Result=null;const originalFetch=window.fetch.bind(window);
      window.fetch=async(...args)=>{const requestUrl=String(args[0]);
        if(window.__g12FailList && requestUrl==='/api/v2/connections' && (args[1]?.method||'GET')==='GET'){
          window.__g12FailList=false;throw new TypeError('fixture list refresh interrupted');}
        const response=await originalFetch(...args);let operation=null;
        try{operation=JSON.parse(args[1]?.body||'{}').operation}catch(_){}
        if(operation==='apply_and_test'){
          if(window.__g12LoseResult){window.__g12LoseResult=false;throw new TypeError('fixture response interrupted');}
          window.__g12Result=await response.clone().json();
          if(window.__g12FailListAfterTest){window.__g12FailListAfterTest=false;window.__g12FailList=true;}}
        return response;};return true;''')
    ui.click('#connections-open')


def secret_input(ui,selector,value):
    # NativeUI.fill records values in interaction.json; never use it for secrets.
    ui.evaluate('const e=document.querySelector('+json.dumps(selector)+');e.value='+json.dumps(value)+
                ';e.dispatchEvent(new Event("input",{bubbles:true}));return true;')
    ui.note('secret_input',selector=selector,logged_value=False)


def choose(ui,name):
    expression='[...document.querySelectorAll("#connection-list button")].find(b=>b.querySelector("strong")?.textContent==='+json.dumps(name)+')'
    ui.wait('!!'+expression)
    ui.evaluate('('+expression+').click();return true;')


def current(ui,cid):return ui.fetch('/api/v2/connections/'+cid)


def new_connection(ui,control,url,name,**patch):
    count=len(control.snapshot())
    ui.click('#connection-new')
    values={'name':name,'base-url':url,'model':'g12-real-type-fixture','max-calls':100,'timeout':2,
            'retries':3,'max-output':1024,**patch}
    for key,value in values.items():ui.fill('#connection-'+key,value)
    ui.fill('#connection-auth','api_key','change')
    ui.checked('#connection-fake',False);ui.checked('#connection-live',False)
    ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已保存版本 1")')
    saved=next(c for c in ui.fetch('/api/v2/connections')['connections'] if c['name']==name)
    assert not saved['fake_gateway'] and saved['auth_mode']=='api_key'
    assert not saved['api_key_present'] and not saved['live_enabled']
    assert len(control.snapshot())==count
    return saved


def key_actions(ui,control,with_header=False,key=None):
    ui.fill('#connection-key-action','update','change')
    secret_input(ui,'#connection-key',key or control.key)
    if with_header:
        ui.fill('#connection-headers-action','update','change')
        secret_input(ui,'#connection-headers',json.dumps({'X-G12-Secret':control.header}))
    ui.checked('#connection-live',True)


def test(ui,control,expected_requests,code=None,double=False):
    before=len(control.snapshot())
    ui.evaluate('window.__g12Result=null;return true;')
    if double:
        ui.evaluate('const b=document.querySelector("#connection-test");b.click();b.click();return true;')
    else:ui.click('#connection-test')
    ui.wait('window.__g12Result!==null && !document.querySelector("#connection-test").disabled',30)
    result=ui.evaluate('window.__g12Result')
    assert result.get('code')==code,(code,result)
    assert result['remote_request_count']==expected_requests,result
    assert len(control.snapshot())-before==expected_requests,(before,control.snapshot())
    ui.note('test_result',code=code,request_delta=expected_requests,operation_id=result['operation_id'],
            credential_epoch=result.get('credential_epoch'),stage=result.get('failure_stage'))
    return result


def close_reopen(ui,control,saved):
    before=len(control.snapshot())
    state=current(ui,saved['connection_id'])
    key_actions(ui,control,with_header=True)
    ui.click('#connections-dialog .dialog-header button')
    ui.wait('!document.querySelector("#connections-dialog").open')
    assert ui.evaluate('["key","headers"].every(k=>!document.getElementById("connection-"+k).value && document.getElementById("connection-"+k+"-action").value==="keep")')
    ui.click('#connections-open');choose(ui,saved['name'])
    reopened=current(ui,saved['connection_id'])
    assert reopened['credential_epoch']==state['credential_epoch']
    assert reopened['api_key_present']==state['api_key_present'] and reopened['live_enabled']==state['live_enabled']
    assert len(control.snapshot())==before
    ui.note('close_reopen_preserves_memory_clears_unsaved_secret_fields',request_delta=0,
            credential_epoch=reopened['credential_epoch'])
    ui.capture('a06-close-reopen-no-request')


def invalid_budget_ui(ui,control,saved):
    before=len(control.snapshot());version=current(ui,saved['connection_id'])['connection_version']
    for field,value in (('max-calls',0),('max-cost','-0.01'),('max-cost','NaN')):
        choose(ui,saved['name']);ui.fill('#connection-'+field,value)
        ui.click('#connection-save')
        ui.wait('!!document.querySelector("#connection-result .issue")')
        assert current(ui,saved['connection_id'])['connection_version']==version
        ui.click('#connection-test')
        ui.wait('document.querySelector("#connection-test-result").textContent.includes("未保存")')
        assert len(control.snapshot())==before
        ui.note('invalid_budget_save_and_test_blocked',field=field,input=value,request_delta=0)
    ui.capture('a03-invalid-budget-zero-request');choose(ui,saved['name'])


def idle_bound_session(ui,control,saved):
    """Create through ordinary controls, then only read the frozen v1 binding."""
    before=len(control.snapshot())
    ui.click('#connections-dialog .dialog-header button');ui.click('#new-scenario')
    ui.fill('#preset-name','electricity','change');ui.fill('#preset-count',2,'change');ui.click('#preset-load')
    ui.wait('document.querySelectorAll("#config-agents tbody tr").length===2 && document.querySelector("#config-resource-unit").value==="kWh"')
    ui.fill('#config-name','连接版本冻结 · 不运行场次')
    ui.fill('#config-policy','model','change');ui.fill('#config-connection',saved['connection_id'],'change')
    ui.fill('#config-cycle-limit',1);ui.fill('#config-interval',0)
    ui.click('#config-validate');ui.wait('!document.querySelector("#config-create").disabled')
    old=ui.state().get('session_id');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id && window.NegoWorkbench.getState().session_id!=='+json.dumps(old))
    sid=ui.state()['session_id'];snap=ui.fetch('/api/v2/sessions/'+sid)
    assert snap['status']=='created' and snap['state']['cycle']==0
    assert snap['model_bindings'] and all(b['connection_id']==saved['connection_id'] and b['connection_version']==1 for b in snap['model_bindings'].values())
    assert len(control.snapshot())==before
    ui.capture('a06-frozen-v1-idle-session')
    ui.note('created_idle_v1_bound_session',session_id=sid,request_delta=0)
    ui.click('#connections-open');choose(ui,saved['name'])
    return {'session_id':sid,'model_bindings':snap['model_bindings'],'config':snap['config'],
            'state':snap['state'],'last_seq':snap['last_seq']}


def assert_frozen_session(ui,control,binding,label):
    before=len(control.snapshot());snap=ui.fetch('/api/v2/sessions/'+binding['session_id'])
    for key in ('model_bindings','config','state','last_seq'):assert snap[key]==binding[key],(label,key)
    assert snap['status']=='created' and len(control.snapshot())==before
    ui.note('frozen_v1_session_unchanged',phase=label,session_id=binding['session_id'],request_delta=0)


def inflight_rotation_ui(ui,control,url):
    saved=new_connection(ui,control,url,'G1.2在途凭据轮换',timeout=30)
    cid=saved['connection_id'];before=len(control.snapshot())
    key_actions(ui,control);control.arrived.clear();control.release.clear();control.mode='held'
    ui.evaluate('window.__g12Result=null;return true;');ui.click('#connection-test')
    try:
        assert control.arrived.wait(5),'fixture did not receive the held request'
        original=current(ui,cid)
        assert control.snapshot()[-1]['key_generation']=='initial'
        assert ui.evaluate('document.querySelector("#connection-test").disabled')
        key_actions(ui,control,key=control.rotated_key);ui.click('#connection-credentials')
        ui.wait('document.querySelector("#connection-result").textContent.includes("本次凭据已补填")')
        rotated=current(ui,cid)
        assert rotated['credential_epoch']!=original['credential_epoch']
        assert len(control.snapshot())==before+1
    finally:
        control.release.set();control.mode='success'
    ui.wait('window.__g12Result!==null && !document.querySelector("#connection-test").disabled',30)
    old_result=ui.evaluate('window.__g12Result');current_state=current(ui,cid)
    assert old_result['passed'] and old_result['credential_epoch']==original['credential_epoch']
    assert current_state['credential_epoch']==rotated['credential_epoch'] and current_state['status']=='configuration_checked'
    assert old_result['connection']['credential_epoch']==rotated['credential_epoch']
    assert rotated['credential_epoch'] in ui.evaluate('document.querySelector("#connection-memory-state").textContent')
    assert original['credential_epoch'] in ui.evaluate('document.querySelector("#connection-test-result").textContent')
    card=ui.evaluate('[...document.querySelectorAll("#connection-list button")].find(b=>b.querySelector("strong")?.textContent==='+json.dumps(saved['name'])+').textContent')
    assert '测试通过' not in card
    assert len(control.snapshot())==before+1
    ui.note('inflight_old_epoch_cannot_mark_rotated_credentials_tested',request_delta=1,
            operation_id=old_result['operation_id'],old_epoch=original['credential_epoch'],current_epoch=rotated['credential_epoch'])
    ui.capture('a05-inflight-credential-rotation')
    new_result=test(ui,control,1)
    assert new_result['credential_epoch']==rotated['credential_epoch'] and new_result['passed']
    assert control.snapshot()[-1]['key_generation']=='rotated'
    return {'connection_id':cid,'old_epoch':original['credential_epoch'],'new_epoch':rotated['credential_epoch'],
            'request_delta':len(control.snapshot())-before,'old_result_did_not_mark_current_epoch_tested':True}


def first_launch(ui,control,url):
    ready(ui)
    saved=new_connection(ui,control,url,'G1.2真实类型本机验收')
    cid=saved['connection_id']
    ui.checked('#connection-live',True)
    missing=test(ui,control,0,'api_key_required')
    assert missing['failure_stage']=='preflight'
    key_actions(ui,control,with_header=True);ui.checked('#connection-live',False)
    inactive=test(ui,control,0,'live_disabled')
    assert inactive['failure_stage']=='preflight' and not inactive['http_sent']
    ui.note('explicit_live_enable_required',request_delta=0)
    key_actions(ui,control,with_header=True)
    success=test(ui,control,1,double=True)
    assert success['passed'] and control.snapshot()[-1]['key_matches'] and control.snapshot()[-1]['header_matches']
    assert control.snapshot()[-1]['max_tokens']<=256
    ui.capture('a01-current-credentials-single-request')
    close_reopen(ui,control,saved)
    invalid_budget_ui(ui,control,saved)

    # Drop only the caller's response after a real successful local HTTP test.
    # The next UI click must query the original operation and not generate again.
    before=len(control.snapshot())
    ui.evaluate('window.__g12LoseResult=true;return true;');ui.click('#connection-test')
    ui.wait('document.querySelector("#connection-test-result").textContent.includes("结果未知") && !document.querySelector("#connection-test").disabled')
    assert len(control.snapshot())==before+1
    ui.evaluate('window.__g12Result=null;return true;');ui.click('#connection-test')
    ui.wait('window.__g12Result!==null && !document.querySelector("#connection-test").disabled')
    recovered=ui.evaluate('window.__g12Result')
    assert recovered['deduplicated'] and recovered['passed']
    assert len(control.snapshot())==before+1
    ui.note('lost_response_same_operation',remote_request_delta=1,operation_id=recovered['operation_id'])

    # A later list refresh failure must not relabel an already observed completed
    # test as unknown or promise to query a deleted operation ID.
    ui.evaluate('window.__g12FailListAfterTest=true;return true;')
    test(ui,control,1)
    assert '结果未知' not in ui.evaluate('document.querySelector("#connection-test-result").textContent')
    assert not ui.evaluate('!!window.__g12FailListAfterTest || !!window.__g12FailList')
    ui.note('completed_test_survives_list_refresh_failure')

    before=len(control.snapshot())
    ui.fill('#connection-model','unsaved-model')
    ui.click('#connection-test')
    ui.wait('document.querySelector("#connection-test-result").textContent.includes("未保存")')
    assert len(control.snapshot())==before
    choose(ui,saved['name'])
    ui.click('#connections-refresh');choose(ui,saved['name'])
    assert current(ui,cid)['api_key_present']
    test(ui,control,1)

    ui.fill('#connection-headers-action','clear','change')
    ui.click('#connection-credentials')
    ui.wait('document.querySelector("#connection-result").textContent.includes("本次凭据已补填")')
    choose(ui,saved['name'])
    assert current(ui,cid)['api_key_present'] and not current(ui,cid)['extra_headers_present']
    test(ui,control,1)
    assert not control.snapshot()[-1]['header_present']
    ui.fill('#connection-key-action','clear','change')
    test(ui,control,0,'api_key_required')
    key_actions(ui,control);test(ui,control,1)
    frozen=idle_bound_session(ui,control,saved)

    name='G1.2版本2沿用凭据'
    before=len(control.snapshot())
    ui.fill('#connection-name',name);ui.checked('#connection-inherit',True)
    ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已保存版本 2")')
    assert ui.evaluate('!["connection-save","connection-copy","connection-model","connection-inherit"].some(id=>document.getElementById(id).disabled)'), 'new saved version must remain editable before/after the connection list refresh'
    ui.note('new_saved_version_remains_editable',connection_version=2)
    assert current(ui,cid)['api_key_present'] and len(control.snapshot())==before
    assert ui.fetch('/api/v2/connections/'+cid+'?version=1')['api_key_present']
    assert_frozen_session(ui,control,frozen,'saved_v2_keeps_idle_v1')
    version2=test(ui,control,1)
    assert version2['passed'] and version2['connection_version']==2
    before=len(control.snapshot())
    ui.fill('#connection-base-url',url+'/changed');ui.checked('#connection-inherit',True)
    ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("重新提供凭据")')
    assert current(ui,cid)['connection_version']==2 and len(control.snapshot())==before
    choose(ui,name)
    ui.click('#connection-copy')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已复制非秘密设置")')
    copied=next(c for c in ui.fetch('/api/v2/connections')['connections'] if c['name']==name+' 副本')
    assert not copied['api_key_present'] and not copied['live_enabled']
    choose(ui,name)

    errors=[]
    for mode,code,stage in [('401','http_rejected','authentication'),('403','http_rejected','authentication'),
                            ('404','http_rejected','http'),('429','rate_limited','http'),('503','gateway_error','http'),
                            ('redirect','http_rejected','http'),
                            ('non_json','parse_error','response_json'),('missing_text','parse_error','response_text'),
                            ('bad_action','parse_error','action_format'),('missing_usage',None,None)]:
        control.mode=mode
        outcome=test(ui,control,1,code)
        assert outcome['failure_stage']==stage,outcome
        if mode=='redirect':
            assert outcome['http_status']==307
            assert all(row['path']=='/v1/chat/completions' and row.get('method')=='POST' for row in control.snapshot())
            ui.note('redirect_not_followed',status=307,request_delta=1)
        errors.append({'mode':mode,'outcome':outcome})
    control.mode='success'
    ui.fill('#connection-timeout',.1);ui.checked('#connection-inherit',True);ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已保存版本 3")')
    control.mode='timeout';timeout=test(ui,control,1,'request_timeout')
    assert timeout['http_sent'] is None
    control.mode='success'
    ui.capture('a07-error-layers-timeout')

    strict=new_connection(ui,control,url,'G1.2严格未知门禁')
    ui.checked('#connection-strict-cost',True);ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已保存版本 2")')
    key_actions(ui,control);control.mode='missing_usage';test(ui,control,1)
    test(ui,control,0,'connection_cost_unknown');control.mode='success'
    limited=new_connection(ui,control,url,'G1.2共享次数上限',**{'max-calls':1})
    key_actions(ui,control);test(ui,control,1);test(ui,control,0,'call_budget_exceeded')
    rotation=inflight_rotation_ui(ui,control,url)

    choose(ui,name)
    ui.capture('a04-memory-status-and-a06-version')
    calls=ui.fetch('/api/v2/connections/'+cid+'/calls')['attempts']
    assert all(row['owner_kind']=='connection_test' and row['max_retries']==0 for row in calls)
    assert all(row['key_matches'] for row in control.snapshot())
    assert not ui.evaluate('window.__g12Errors')
    result={'connection_id':cid,'name':name,'version':3,'requests':len(control.snapshot()),
            'outcomes':errors,'strict_connection_id':strict['connection_id'],'limited_connection_id':limited['connection_id'],
            'frozen_v1_session':frozen,'inflight_rotation':rotation,
            'physical_keyboard_verified':False,'human_visual_review_verified':False,'remote_service_tested':False}
    save(ui,'g12-ui-first-result.json',result)
    return result


def second_launch(ui,control,saved):
    ready(ui)
    before=len(control.snapshot())
    assert before==saved['requests']
    choose(ui,saved['name'])
    restored=current(ui,saved['connection_id'])
    assert not restored['api_key_present'] and not restored['live_enabled']
    assert_frozen_session(ui,control,saved['frozen_v1_session'],'restart_with_latest_v3')
    ui.checked('#connection-live',True);test(ui,control,0,'api_key_required')
    key_actions(ui,control);control.mode='success';result=test(ui,control,1)
    assert result['passed'] and result['connection_version']==3
    assert not ui.evaluate('window.__g12Errors')
    ui.capture('a06-restart-explicit-credentials')
    return {'no_auto_request_on_restart':True,'secrets_not_restored':True,'explicit_restore_test_passed':True,
            'request_delta':len(control.snapshot())-before,'connection_id':saved['connection_id']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True)
    parser.add_argument('--evidence-dir',required=True)
    args=parser.parse_args();args.replay=None
    paths=RuntimePaths.create(runtime=args.runtime_root).activate()
    root=paths.directory(args.evidence_dir)
    if any((root/name).exists() for name in ('first','restart')):raise FileExistsError('Use a new evidence directory')
    report={}
    with gateway() as (control,url):
        try:
            first=deepcopy(args);first.evidence_dir=str(root/'first')
            report['first']=run(first,lambda ui:first_launch(ui,control,url))
            restart=deepcopy(args);restart.evidence_dir=str(root/'restart')
            report['restart']=run(restart,lambda ui:second_launch(ui,control,report['first']['result']))
            report['passed']=all(report[key]['status']=='passed' for key in ('first','restart'))
            # Persist the result payloads before scanning them. Only scan
            # metadata (paths/counts/errors, never secrets) is appended later.
            (root/'fixture-requests.json').write_text(json.dumps(control.snapshot(),ensure_ascii=False,indent=2),encoding='utf-8')
            (root/'two-launch-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            report['secret_scan']=scan_secrets(paths.runtime,root,(control.key,control.rotated_key,control.header))
            report['passed']=report['passed'] and report['secret_scan']['passed']
        except BaseException:
            report['passed']=False
            raise
        finally:
            (root/'fixture-requests.json').write_text(json.dumps(control.snapshot(),ensure_ascii=False,indent=2),encoding='utf-8')
            (root/'two-launch-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'evidence':str(root),'passed':report['passed']},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
