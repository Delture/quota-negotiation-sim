"""Freeze exact v1 synthetic behavior from the unchanged audited baseline modules."""
import sys
from pathlib import Path
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
paths=RuntimePaths.create().activate()
from baselines import RuleAgentPool,get_round_orders
from config import SCENARIOS,ENTERPRISES
from market import MarketEnv
import hashlib
import json
import subprocess


def traces():
    cases=[]
    for name in SCENARIOS:
        for index in range(5):
            env=MarketEnv(name)
            pool=RuleAgentPool()
            logs=[]
            for order in get_round_orders(index):
                logs.append(env.step(pool.decide_round({a:env.get_agent_view(a) for a in order}),order))
            cases.append({'scenario':name,'rotation':index,'rounds':logs,'final':env.snapshot()})
    env=MarketEnv('normal_100')
    half_offer={'action':'offer','direction':'sell','to_id':'A','qty':1,'comp':0.5}
    first=env.step({'E':half_offer},list(ENTERPRISES))
    oid=next(e['offer_id'] for e in first['actions'] if e['status']=='registered')
    half=env.step({'A':{'action':'accept','offer_id':oid}},list(ENTERPRISES))
    env.reset_period(2,85,17)
    return {'cases':cases,'half_compensation':half,'period_reset':env.snapshot()}


if __name__=='__main__':
    expected='2474a5b6645b1bb4b22dbdab20129f8bdc66d6af'
    for name in ('config.py','market.py','baselines.py'):
        original=subprocess.check_output(['git','show',expected+':'+name],cwd=ROOT)
        current=(ROOT/name).read_bytes()
        if current.replace(b'\r\n',b'\n')!=original.replace(b'\r\n',b'\n'):
            raise RuntimeError(name+' differs from audited baseline')
    target=paths.checked(ROOT/'tests/fixtures/legacy_v1_2474a5b.json')
    if target.exists():raise FileExistsError(target)
    target.parent.mkdir(parents=True,exist_ok=True)
    data={'source_sha':expected,'protocol_version':'legacy_v1',**traces()}
    target.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps({'fixture':str(target),'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'cases':len(data['cases'])}))
