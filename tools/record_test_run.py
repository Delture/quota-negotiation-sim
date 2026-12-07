"""Save unedited test output plus exit status in the G1 evidence directory."""
import sys
from pathlib import Path
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
paths=RuntimePaths.create().activate()
import subprocess
import json
from datetime import datetime,timezone

pattern=sys.argv[1] if len(sys.argv)>1 else 'test*.py'
name=sys.argv[2] if len(sys.argv)>2 else datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
folder=paths.directory(paths.workspace/'规划/执行记录/G1/tests')
target=paths.checked(folder/(name+'.log'))
if target.exists():raise FileExistsError(target)
command=[sys.executable,'-B',str(ROOT/'tools/run_tests.py'),pattern]
with target.open('w',encoding='utf-8') as log:
    result=subprocess.run(command,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,env={**__import__('os').environ,'PYTHONIOENCODING':'utf-8'})
report={'command':command,'pattern':pattern,'exit_code':result.returncode,'log':str(target),'timestamp':datetime.now(timezone.utc).isoformat()}
target.with_suffix('.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(report,ensure_ascii=False))
print(target.read_text(encoding='utf-8')[-5000:])
raise SystemExit(result.returncode)
