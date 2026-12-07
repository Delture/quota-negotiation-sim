"""Run an isolated command and retain its exact output and exit status for G1.1."""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
import os
from runtime_paths import RuntimePaths
paths = RuntimePaths.create(runtime=os.environ.get('NEGO_RUNTIME_ROOT','data/g1.1-tests/runner')).activate()
import argparse
import json
import subprocess
from datetime import datetime, timezone
if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('name')
    parser.add_argument('command',nargs=argparse.REMAINDER)
    args=parser.parse_args()
    if not args.name or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in args.name):
        parser.error('name must be a simple evidence label')
    command=args.command or [sys.executable,'-B',str(ROOT/'tools/run_tests.py'),'test*.py']
    if command[0]=='python': command[0]=sys.executable
    folder=paths.checked(paths.workspace/'规划/执行记录/G1.1'/args.name)
    folder.mkdir(parents=True,exist_ok=False)
    started=datetime.now(timezone.utc).isoformat()
    with (folder/'output.log').open('w',encoding='utf-8') as log:
        result=subprocess.run(command,cwd=ROOT,env={**os.environ,'PYTHONIOENCODING':'utf-8'},stdout=log,stderr=subprocess.STDOUT)
    report={'command':command,'cwd':str(ROOT),'runtime':str(paths.runtime),'started_at':started,
            'ended_at':datetime.now(timezone.utc).isoformat(),'exit_code':result.returncode}
    (folder/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    print((folder/'output.log').read_text(encoding='utf-8')[-6000:])
    return result.returncode

if __name__=='__main__': raise SystemExit(main())
