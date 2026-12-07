"""Hold an isolated desktop for independently driven native input, recording its build.

The --acceptance variant prepares a real history fixture and records trusted key
events; all physical input is supplied separately through Computer Use. The normal
variant has no bridge and only observes the resulting database after the UI exits.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run
from ui_g11_acceptance import ready, cursor_fixture, import_config, save
from ui_desktop_probe import process_snapshot, descendants, matching_processes, verify_profile, close_own_window
from window_capture_probe import capture_window


def hold(ui):
    ready(ui)
    import_config(ui,cursor_fixture(),'keyboard-fixture')
    data=ui.export('json','keyboard-run')
    ui.fill('#granularity','event','change')
    ui.evaluate('window.__nativeKeys=[];document.addEventListener("keydown",e=>window.__nativeKeys.push({key:e.key,isTrusted:e.isTrusted,target:e.target.getAttribute("aria-label"),tag:e.target.tagName}),true);return true;')
    ui.capture('keyboard-ready')
    save(ui,'ready.json',{'session_id':data['session']['id'],'method':'bridge-prepared fixture; native inputs supplied independently'})
    end=time.monotonic()+1200
    while not (ui.evidence/'finish.json').exists():
        if time.monotonic()>end:raise TimeoutError('Native input session did not finish')
        time.sleep(.2)
    keys=ui.evaluate('window.__nativeKeys')
    save(ui,'trusted-keys.json',keys)
    ui.capture('keyboard-final')
    claims=json.loads((ui.evidence/'finish.json').read_text(encoding='utf-8'))
    assert claims.get('verified') is True
    assert all(any(k['key']==key and k['isTrusted'] for k in keys) for key in ('Tab','Enter'))
    return {'session_id':data['session']['id'],'keys':keys,'verification':claims}


def normal(args):
    paths=RuntimePaths.create(runtime=args.runtime_root).activate()
    exe=paths.checked(args.exe);evidence=paths.directory(args.evidence_dir)
    if any(evidence.iterdir()):raise FileExistsError(evidence)
    manifest=exe.parent/'build-manifest.json';meta=json.loads(manifest.read_text(encoding='utf-8'))
    sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    command=[str(exe),'--workspace',str(paths.workspace),'--runtime-root',str(paths.runtime)]
    env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
    report={'command':command,'method':'normal_EXE_no_bridge_native_Computer_Use',
        'artifact_sha256':sha(exe),'build_manifest_sha256':sha(manifest),'runtime_sha256':meta['runtime_sha256'],'status':'running'}
    with (evidence/'stdout.log').open('w',encoding='utf-8') as out,(evidence/'stderr.log').open('w',encoding='utf-8') as err:
        process=subprocess.Popen(command,cwd=exe.parent,env=env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
        report['desktop_pid']=process.pid
        tracked=[]
        try:
            end=time.monotonic()+40
            while time.monotonic()<end:
                tracked=descendants(process_snapshot(env),process.pid)
                if any(r['Name'].lower()=='msedgewebview2.exe' and '--type=renderer' in (r.get('CommandLine') or '') for r in tracked):break
                if process.poll() is not None:raise RuntimeError('Desktop exited early')
                time.sleep(.2)
            else:raise TimeoutError('No WebView renderer')
            report['webview_paths']=verify_profile(tracked,paths,paths.runtime/'webview')
            assert all('--remote-debugging' not in (r.get('CommandLine') or '') for r in tracked)
            report['startup_capture']=capture_window(process.pid,evidence/'normal-start.png')
            (evidence/'ready.json').write_text(json.dumps({'desktop_pid':process.pid,'command':command},ensure_ascii=False),encoding='utf-8')
            end=time.monotonic()+1200
            while process.poll() is None and not (evidence/'finish.json').exists():
                if time.monotonic()>end:raise TimeoutError('Normal input session did not finish')
                time.sleep(.2)
            if process.poll() is None:
                report['final_capture']=capture_window(process.pid,evidence/'normal-final.png')
                close_own_window(process.pid);process.wait(timeout=15)
            claims=json.loads((evidence/'finish.json').read_text(encoding='utf-8'))
            assert claims.get('verified') is True
            report['verification']=claims
            dbpath=paths.runtime/'negotiation-v2.db'
            with sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True) as conn:
                report['sessions']=[{'id':r[0],'status':r[1],'cycle':json.loads(r[2])['cycle']} for r in conn.execute('SELECT id,status,state FROM v2_sessions')]
                report['call_count']=conn.execute('SELECT count(*) FROM v2_calls').fetchone()[0]
                report['integrity_check']=conn.execute('PRAGMA integrity_check').fetchone()[0]
            assert report['sessions'] and any(s['cycle']>=1 for s in report['sessions'])
            assert report['call_count']==0 and report['integrity_check']=='ok'
            report['status']='passed'
        except BaseException as exc:
            report.update(status='failed',error=str(exc));raise
        finally:
            if process.poll() is None:
                close_own_window(process.pid)
                try:process.wait(timeout=15)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10)
            report['exit_code']=process.returncode
            end=time.monotonic()+12
            while True:
                remaining=matching_processes(process_snapshot(env),tracked)
                if not remaining or time.monotonic()>=end:break
                time.sleep(.2)
            report['remaining_owned_pids']=[r['ProcessId'] for r in remaining]
            if remaining:report['status']='failed'
            report['artifact_unchanged']=sha(exe)==report['artifact_sha256']
            (evidence/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('exe','runtime-root','evidence-dir'):p.add_argument('--'+name,required=True)
    p.add_argument('--acceptance',action='store_true');p.add_argument('--replay')
    args=p.parse_args()
    result=run(args,hold) if args.acceptance else normal(args)
    print(json.dumps(result,ensure_ascii=False,indent=2))
