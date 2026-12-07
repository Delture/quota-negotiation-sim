"""Normal production desktop startup audit; no inspection bridge or keyboard input."""
import argparse,hashlib,json,os,subprocess,sys,time
from pathlib import Path
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_desktop_probe import process_snapshot,descendants,verify_profile,close_own_window,matching_processes
from window_capture_probe import capture_window


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def run(exe,runtime,evidence):
    paths=RuntimePaths.create(ROOT.parent,runtime).activate()
    exe=paths.checked(exe);evidence=paths.directory(evidence)
    if any(evidence.iterdir()):raise FileExistsError('Use a new evidence directory')
    env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
    command=[str(exe),'--workspace',str(paths.workspace),'--runtime-root',str(paths.runtime)]
    manifest=exe.parent/'build-manifest.json'
    meta=json.loads(manifest.read_text(encoding='utf-8'))
    report={'command':command,'method':'normal_production_EXE_native_window_capture_no_test_flags',
            'artifact_sha256':sha(exe),'build_manifest_sha256':sha(manifest),'runtime_sha256':meta['runtime_sha256'],
            'started_at':time.time(),'keys_sent':0,'status':'running'}
    before={str(p) for p in (paths.workspace/'.agent_tmp').glob('nego-v2-listen-*')}
    with (evidence/'stdout.log').open('w',encoding='utf-8') as out,(evidence/'stderr.log').open('w',encoding='utf-8') as err:
        process=subprocess.Popen(command,cwd=exe.parent,env=env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
        report['desktop_pid']=process.pid;owned=set()
        try:
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                if process.poll() is not None:raise RuntimeError('Desktop exited '+str(process.returncode))
                children=descendants(process_snapshot(env),process.pid)
                if any(row['Name'].lower()=='msedgewebview2.exe' and '--type=renderer' in (row.get('CommandLine') or '') for row in children):break
                time.sleep(.2)
            else:raise TimeoutError('WebView renderer did not start')
            time.sleep(1)
            report['capture']=capture_window(process.pid,evidence/'production-window.png')
            children=descendants(process_snapshot(env),process.pid);owned={row['ProcessId'] for row in children}
            report['webview_paths']=verify_profile(children,paths,paths.runtime/'webview')
            report['owned_processes']=children
            assert all('--remote-debugging' not in (row.get('CommandLine') or '') for row in children)
            script='[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress'
            raw=subprocess.check_output(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],env=env,text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW)
            listeners=[row for row in json.loads(raw) if row['OwningProcess'] in owned]
            backend_pids={row['ProcessId'] for row in children if row['Name']=='NegoBackend-v2.exe'}
            assert listeners and all(row['OwningProcess'] in backend_pids and row['LocalAddress']=='127.0.0.1' for row in listeners),listeners
            report['listeners']=listeners
            report['no_bridge_or_cdp_listener']=True
            report['no_debugging_switches']=True
            report['devtools_active_port_files']=[str(p) for p in (paths.runtime/'webview').rglob('DevToolsActivePort')]
            assert not report['devtools_active_port_files']
            report['close_handles']=close_own_window(process.pid)
            process.wait(timeout=15)
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                remaining=[row['ProcessId'] for row in matching_processes(process_snapshot(env),children)]
                if not remaining:break
                time.sleep(.2)
            assert not remaining,remaining
            report['remaining_owned_pids']=remaining
            report['exit_code']=process.returncode
            assert process.returncode==0
            assert before=={str(p) for p in (paths.workspace/'.agent_tmp').glob('nego-v2-listen-*')}
            report['handshake_files_cleaned']=True
            assert sha(exe)==report['artifact_sha256']==meta['artifacts'][exe.name]
            assert sha(paths.workspace/'QuotaNegotiation.exe')=='817c50fd96f16592c01d719a8612170eeb4a41ee8b1f40d6bf4c883a6796c19e'
            report['artifact_unchanged']=True;report['old_exe_unchanged']=True;report['status']='passed'
        except BaseException as exc:
            report.update(status='failed',error=str(exc));raise
        finally:
            if process.poll() is None:
                close_own_window(process.pid)
                try:process.wait(timeout=15)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10);report['forced_termination']=True
            report['finished_at']=time.time()
            (evidence/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exe',required=True);p.add_argument('--runtime-root',required=True);p.add_argument('--evidence-dir',required=True)
    args=p.parse_args()
    print(json.dumps(run(args.exe,args.runtime_root,args.evidence_dir),ensure_ascii=False,indent=2))
