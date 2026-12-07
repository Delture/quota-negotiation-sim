"""Diagnose an owned desktop window, CDP listener and profile without browser launch."""
import argparse,json,os,socket,subprocess,sys,time
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_desktop_probe import process_snapshot,descendants,close_own_window,safe_url
from window_capture_probe import capture_window

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--exe',required=True)
    parser.add_argument('--runtime-root',required=True)
    parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--port',type=int,default=0)
    args=parser.parse_args()
    p=RuntimePaths.create(ROOT.parent,args.runtime_root).activate()
    env=os.environ.copy();exe=p.checked(args.exe);ev=p.directory(args.evidence_dir)
    command=[str(exe),'--workspace',str(p.workspace),'--runtime-root',str(p.runtime)]
    command+=['--inspect-port',str(args.port)] if args.port else ['--inspect-auto']
    proc=subprocess.Popen(command,env=env,cwd=exe.parent,creationflags=subprocess.CREATE_NO_WINDOW)
    report={'pid':proc.pid,'command':command}
    try:
        for _ in range(40):
            time.sleep(.25)
            files=list((p.runtime/'webview').rglob('DevToolsActivePort')) if (p.runtime/'webview').exists() else []
            if files:break
        report['capture']=capture_window(proc.pid,ev/'native-window.png')
        report['owned_processes']=descendants(process_snapshot(env),proc.pid)
        report['active_port_files']=[{'path':str(f),'text':f.read_text()} for f in files]
        script='[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress'
        raw=subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],env=env,text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW)
        own={r['ProcessId'] for r in report['owned_processes']}
        report['listeners']=[r for r in json.loads(raw) if r['OwningProcess'] in own or r['LocalPort']==args.port]
        opener=build_opener(ProxyHandler({}))
        ports=[int(f.read_text().splitlines()[0]) for f in files]
        if args.port:ports.append(args.port)
        report['ports']={}
        for port in set(ports):
            item={};report['ports'][port]=item
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=1):item['tcp_connected']=True
            except Exception as exc:item['tcp_connected']=False;item['tcp_error']=str(exc)
            for endpoint in ['/json/version','/json/list']:
                try:
                    with opener.open(f'http://127.0.0.1:{port}'+endpoint,timeout=2) as reply:result=json.load(reply)
                    if isinstance(result,list):
                        for row in result:
                            for key in ('url','webSocketDebuggerUrl','devtoolsFrontendUrl'):
                                if key in row:row[key]=safe_url(row[key])
                    item[endpoint]=result
                except Exception as exc:item[endpoint]=str(exc)
    finally:
        report['close_handles']=close_own_window(proc.pid)
        proc.wait(timeout=15);report['exit_code']=proc.returncode
        (ev/'diagnostic.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({k:v for k,v in report.items() if k!='owned_processes'},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
