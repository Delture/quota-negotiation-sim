"""Exercise normal DOM controls in the actual Go WebView through its acceptance-only native bridge.

The bridge uses MyGo Page.Eval/CapturePage, is absent from the production binary,
and never creates a browser profile outside the application's verified workspace.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_desktop_probe import process_snapshot,descendants,verify_profile,close_own_window,matching_processes
from recompute_export import verify


class NativeUI:
    def __init__(self,access,evidence):
        self.base=access.get('url') or 'http://127.0.0.1:'+str(access['port'])
        self.token=access['token']
        self.client=build_opener(ProxyHandler({}))
        self.evidence=evidence
        self.steps=[]

    def call(self,path,body=None):
        request=Request(self.base+path,data=None if body is None else json.dumps(body).encode(),
                        headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        try:
            with self.client.open(request,timeout=40) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f'native_bridge {exc.code}: '+exc.read().decode('utf-8','replace')) from exc

    def evaluate(self,code):
        value=self.call('/eval',{'code':code})
        if value.get('error'):raise RuntimeError(value['error'])
        return value.get('result')

    def note(self,name,**data):
        self.steps.append({'step':name,'time':time.time(),**data})
        (self.evidence/'interaction.json').write_text(json.dumps(self.steps,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'progress':name,**{k:v for k,v in data.items() if k in ('session_id','count','cycle','path')}},ensure_ascii=False),flush=True)

    def wait(self,expression,timeout=20):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            try:
                if self.evaluate(expression):return
            except Exception:
                if time.monotonic()>end-1:raise
            time.sleep(.1)
        raise AssertionError('UI wait timed out: '+expression+'; '+str(self.evaluate('document.querySelector("#notice")?.textContent')))

    def click(self,selector):
        self.wait(f'!!document.querySelector({json.dumps(selector)}) && !document.querySelector({json.dumps(selector)}).disabled')
        self.evaluate(f'const e=document.querySelector({json.dumps(selector)});e.scrollIntoView({{block:"center"}});if(typeof e.click==="function")e.click();else e.dispatchEvent(new MouseEvent("click",{{bubbles:true}}));return true;')
        self.note('click',selector=selector)

    def fill(self,selector,value,event='input'):
        self.evaluate(f'const e=document.querySelector({json.dumps(selector)});e.value={json.dumps(str(value))};e.dispatchEvent(new Event({json.dumps(event)},{{bubbles:true}}));return e.value;')
        self.note('fill',selector=selector,value=str(value))

    def checked(self,selector,value):
        self.evaluate(f'const e=document.querySelector({json.dumps(selector)});e.checked={json.dumps(value)};e.dispatchEvent(new Event("change",{{bubbles:true}}));return e.checked;')

    def state(self):return self.evaluate('window.NegoWorkbench.getState()')

    def capture(self,name):
        # Capture the settled application state rather than the middle of a
        # finite CSS entrance/hover animation. Infinite animations do not block.
        self.evaluate('return Promise.all(document.getAnimations().filter(a=>a.effect.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>null))).then(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)))));')
        result=self.call('/capture',{'name':name+'.png'})
        self.note('capture',path=result.get('path'),ui=self.state())
        return result

    def fetch(self,path):
        return self.evaluate('return fetch('+json.dumps(path)+', {credentials:"same-origin"}).then(r=>{if(!r.ok)throw Error(r.status);return r.json()})')

    def inject_file(self,name,text):
        # Dispatch the real file-input change path, retaining raw source bytes.
        self.evaluate('const input=document.querySelector("#scenario-file");const dt=new DataTransfer();dt.items.add(new File(['+json.dumps(text)+'],'+json.dumps(name)+',{type:"application/json"}));input.files=dt.files;input.dispatchEvent(new Event("change",{bubbles:true}));return true;')
        self.note('file_input',filename=name)

    def export(self,format,label):
        # Observe the Blob created by the product's normal export button. Native
        # download remains enabled and its path is separately inspected.
        self.evaluate('window.__testExport=null;if(!window.__testOriginalBlobURL){window.__testOriginalBlobURL=URL.createObjectURL.bind(URL);URL.createObjectURL=(blob)=>{blob.text().then(text=>window.__testExport={text,type:blob.type});return window.__testOriginalBlobURL(blob)}};return true;')
        self.click('#export-'+format)
        self.wait('window.__testExport!==null',30)
        data=self.evaluate('window.__testExport')
        target=self.evidence/(label+'.'+format)
        target.write_text(data['text'],encoding='utf-8')
        self.note('export',format=format,path=str(target),ui=self.state())
        if format=='json':
            payload=json.loads(data['text']);result=verify(payload)
            target.with_name(label+'-recomputed.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            self.note('recompute',**result)
            return payload
        return str(target)

    def create_preset(self,count,cycles='',policy='rule'):
        if not self.evaluate('document.querySelector("#scenario-dialog").open'):self.click('#new-scenario')
        self.fill('#preset-count',count,'change');self.click('#preset-load')
        time.sleep(.25)
        self.wait(f'document.querySelectorAll("#config-agents tbody tr").length==={count}')
        self.fill('#config-cycle-limit',cycles);self.fill('#config-interval',250)
        self.fill('#config-policy',policy,'change')
        old=self.state().get('session_id')
        self.click('#config-validate');self.click('#config-create')
        self.wait('window.NegoWorkbench.getState().session_id && window.NegoWorkbench.getState().session_id!=='+json.dumps(old))
        self.note('created',count=count,session_id=self.state()['session_id'])
        return self.state()['session_id']

    def import_scene(self,filename):
        if not self.evaluate('document.querySelector("#scenario-dialog").open'):self.click('#new-scenario')
        path=ROOT/'scenarios'/filename
        config=json.loads(path.read_text(encoding='utf-8'))
        self.inject_file(filename,path.read_text(encoding='utf-8'))
        self.wait('document.querySelector("#config-name").value==='+json.dumps(config['name']))
        old=self.state().get('session_id')
        self.click('#config-validate');self.click('#config-create')
        self.wait('window.NegoWorkbench.getState().session_id!=='+json.dumps(old))
        self.click('#run-start')
        self.wait('document.querySelector("#run-status").textContent==="已完成"',30)
        self.note('fixture_run',filename=filename,session_id=self.state()['session_id'])
        return self.state()['session_id']

    def select_event(self,event):
        self.checked('#event-selected-only',False)
        self.fill('#event-kind','all','change')
        seq=event['seq']
        # Event is in recent fixture window. Click the rendered event row.
        selector=f'[...document.querySelectorAll("#event-list .event-row")].find(e=>e.querySelector(".event-seq").textContent.endsWith("#{seq}"))'
        self.wait('!!'+selector)
        self.evaluate(f'const e={selector};e.scrollIntoView({{block:"center"}});e.click();return true;')
        self.wait(f'window.NegoWorkbench.getState().event_seq==={seq}')
        self.wait(f'document.querySelector("#event-detail").textContent.includes("#{seq}")')
        self.note('select_event',session_id=self.state()['session_id'],event_seq=seq,type=event['type'])


def full_exercise(ui):
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("已连接")')
    ui.evaluate('window.__uiErrors=[];window.addEventListener("error",e=>window.__uiErrors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__uiErrors.push(String(e.reason)));return true;')
    ids=[]
    for count in (2,5,8):
        sid=ui.create_preset(count)
        ui.click('#run-start');ui.wait('window.NegoWorkbench.getState().latest_cycle>=7',30)
        ui.click('#run-pause');ui.wait('document.querySelector("#run-status").textContent==="已暂停"')
        before=ui.state()['latest_cycle']
        ui.click('#run-step');ui.wait(f'window.NegoWorkbench.getState().latest_cycle==={before+1} && document.querySelector("#run-status").textContent==="已暂停"')
        ui.capture(f'agents-{count}-single-step')
        ui.click('#run-resume');ui.wait(f'window.NegoWorkbench.getState().latest_cycle>{before+1}')
        ui.click('#run-stop');ui.wait('document.querySelector("#run-status").textContent==="已结束"')
        ui.note('continuous_control_pass',count=count,session_id=sid,before=before,after_step=before+1)
        ids.append(sid)
    guide=ui.import_scene('acceptance-guide-cut85.json')
    data=ui.export('json','guide-run');ui.export('csv','guide-metrics');html=ui.export('html','guide-offline')
    trade=next(e for e in data['events'] if e['type']=='trade' and e['payload']['buyer_id']=='C' and e['payload']['seller_id']=='D' and e['payload']['qty']==2)
    ui.select_event(trade)
    ui.wait('document.querySelector("#granularity").value==="event"')
    detail=ui.evaluate('document.querySelector("#event-detail").innerText')
    assert '125.00' in detail and '79.00' in detail,detail
    assert ui.evaluate('["resource","bill","utility"].every(k=>document.querySelector("#chart-"+k+" svg"))')
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;')
    ui.capture('guide-trade-three-charts')
    ui.note('guide_trade_values',session_id=guide,event_seq=trade['seq'],before=trade['payload']['before'],after=trade['payload']['after'],ui=ui.state())
    ui.click('#return-live')
    budget=ui.import_scene('acceptance-budget-block.json')
    blocked_data=ui.export('json','budget-run')
    blocked=next(e for e in blocked_data['events'] if e['type']=='blocked' and e['payload'].get('code')=='budget_exceeded')
    ui.select_event(blocked);ui.capture('budget-accepted-blocked')
    assert '56.00' in ui.evaluate('document.querySelector("#event-detail").innerText')
    ui.click('#return-live')
    chain_id=ui.import_scene('acceptance-late-chain.json')
    chain=ui.export('json','late-chain')
    assert {'offer','counter','accepted','trade','rejected','expired'}<={e['type'] for e in chain['events']}
    last=next(e for e in chain['events'] if e['type']=='trade')
    ui.select_event(last);ui.capture('late-trade-and-chain');ui.click('#return-live')
    # Compare two actual sessions through the ordinary experiment entrance.
    ui.click('#nav-experiments');ui.fill('#compare-left',guide,'change');ui.fill('#compare-right',budget,'change');ui.click('#compare-run')
    ui.wait('document.querySelector("#comparison-result table")!==null');ui.capture('two-run-comparison')
    ui.click('#nav-negotiate')
    # Form-based intake remains available without a model connection.
    ui.click('#new-scenario');ui.click('#intake-open')
    ui.wait('!document.querySelector("#intake-confirm").disabled')
    ui.fill('#intake-input','按所选合成示例梳理配额分配，预算是本时段模型总账单上限，先明确采用示例假设。')
    ui.click('#intake-send');ui.wait('document.querySelector("#intake-messages").textContent.includes("明确采用示例假设")')
    ui.click('#intake-confirm');ui.capture('intake-current-revision-confirmed');ui.click('#intake-generate')
    ui.wait('!document.querySelector("#intake-dialog").open')
    ui.click('#config-create');ui.click('#run-step')
    ui.wait('window.NegoWorkbench.getState().latest_cycle===1 && document.querySelector("#run-status").textContent==="已暂停"')
    ui.capture('intake-created-running');intake_run=ui.state()['session_id']
    # Reload verifies cookie authentication and old local profile credential cleanup.
    ui.evaluate('localStorage.setItem("quota.orca.connection.v1",JSON.stringify({api_key:"old-profile-test-key"}));location.reload();return true;')
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("已连接")')
    assert ui.evaluate('localStorage.getItem("quota.orca.connection.v1")') is None
    ui.note('workspace_profile_credential_cleanup_passed')
    errors=ui.evaluate('window.__uiErrors||[]')
    assert not errors,errors
    return {'session_ids':ids,'guide_session':guide,'budget_session':budget,'chain_session':chain_id,'intake_session':intake_run,
            'guide_event_seq':trade['seq'],'offline_html':html,'step_count':len(ui.steps)}


def run(args,exercise_fn=full_exercise):
    paths=RuntimePaths.create(runtime=args.runtime_root).activate()
    evidence=paths.directory(args.evidence_dir)
    exe=paths.checked(args.exe)
    access=evidence/'access.json'
    if access.exists():raise FileExistsError(access)
    env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONUTF8='1')
    command=[str(exe),'--workspace',str(paths.workspace),'--runtime-root',str(paths.runtime),'--ui-test-output',str(evidence)]
    device_scale=getattr(args,'device_scale',None)
    if device_scale is not None:
        device_scale=str(device_scale)
        if device_scale not in ('1','1.25','1.5'):raise ValueError('device_scale must be 1, 1.25 or 1.5')
        command+=['--ui-device-scale',device_scale]
    if args.replay:command+=['--replay',str(paths.checked(args.replay))]
    report={'command':command,'status':'running','started_at':time.time(),'method':'real_Go_WebView_MyGo_native_acceptance_bridge'}
    report['artifact_sha256']=hashlib.sha256(exe.read_bytes()).hexdigest()
    manifest=exe.parent/'build-manifest.json'
    if manifest.exists():
        report['build_manifest_sha256']=hashlib.sha256(manifest.read_bytes()).hexdigest()
        report['runtime_sha256']=json.loads(manifest.read_text(encoding='utf-8'))['runtime_sha256']
    ui=None
    with (evidence/'stdout.log').open('w',encoding='utf-8') as out,(evidence/'stderr.log').open('w',encoding='utf-8') as err:
        process=subprocess.Popen(command,cwd=exe.parent,env=env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
        report['desktop_pid']=process.pid
        try:
            end=time.monotonic()+40
            while not access.exists():
                if process.poll() is not None:raise RuntimeError('desktop exited '+str(process.returncode))
                if time.monotonic()>end:raise TimeoutError('native bridge not ready')
                time.sleep(.1)
            handshake=json.loads(access.read_text(encoding='utf-8'))
            ui=NativeUI(handshake,evidence)
            ui.wait('document.readyState!=="loading" && location.hostname==="127.0.0.1"',30)
            children=descendants(process_snapshot(env),process.pid)
            report['webview_paths']=verify_profile(children,paths,paths.runtime/'webview')
            report['owned_pids']=[r['ProcessId'] for r in children]
            report['owned_process_identities']=[{'ProcessId':r['ProcessId'],'CreatedUtc':r['CreatedUtc'],'Name':r['Name']} for r in children]
            report['result']=exercise_fn(ui)
            report['status']='passed'
        except BaseException as exc:
            report.update(status='failed',error=str(exc))
            if ui:
                try:ui.capture('failure-state')
                except Exception:pass
            raise
        finally:
            if process.poll() is None:
                close_own_window(process.pid)
                try:process.wait(timeout=15)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10);report['forced_termination']=True
            report['exit_code']=process.returncode
            report['artifact_unchanged']=hashlib.sha256(exe.read_bytes()).hexdigest()==report['artifact_sha256']
            owned=report.get('owned_process_identities',[])
            end=time.monotonic()+12
            while True:
                report['remaining_owned_pids']=[r['ProcessId'] for r in matching_processes(process_snapshot(env),owned)]
                if not report['remaining_owned_pids'] or time.monotonic()>=end:break
                time.sleep(.2)
            if report['remaining_owned_pids']:
                report['status']='failed'
                report['cleanup_error']='owned_processes_remain'
            report['finished_at']=time.time()
            (evidence/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exe',required=True);p.add_argument('--runtime-root',required=True);p.add_argument('--evidence-dir',required=True)
    p.add_argument('--replay')
    args=p.parse_args()
    print(json.dumps(run(args),ensure_ascii=False,indent=2))
