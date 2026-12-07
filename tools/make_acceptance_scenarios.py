"""Create reviewable scripted scenarios for the guide's normal-entry acceptance cases."""
import sys
from pathlib import Path
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
paths=RuntimePaths.create().activate()
from scenario import preset,normalize
import json
from copy import deepcopy


def save(name,config,scripts,cycles=10):
    config['name']=name
    config['id']=name
    config['run'].update(cycle_limit=cycles,interval_ms=150)
    config['sources'].append({'kind':'acceptance_fixture','guide':'v1.2 section 8.3','description':'明确的固定策略输入；由真实协议裁决并提交，不是伪造指标'})
    for agent in config['agents']:
        agent['policy']={'kind':'scripted','actions':scripts.get(agent['id'],{})}
    config=normalize(config)
    target=paths.checked(ROOT/'scenarios'/('acceptance-'+name+'.json'))
    target.write_text(json.dumps(config,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return str(target)


def sell(to,qty,comp):return {'action':'offer','to_id':to,'direction':'sell','qty':qty,'comp':comp,'reason':'固定验收条款，待协议独立裁决'}
def accept(sender):return {'action':'accept','offer_from':sender,'reason':'固定验收接受意向，仍须完整复核'}


if __name__=='__main__':
    files=[]
    legacy=json.loads((ROOT/'tests/fixtures/legacy_v1_2474a5b.json').read_text(encoding='utf-8'))
    case=next(c for c in legacy['cases'] if c['scenario']=='cut_85' and c['rotation']==0)
    scripts={a:{} for a in 'ABCDE'}
    for log in case['rounds']:
        for event in log['actions']:
            action=deepcopy(event['submitted'])
            if 'comp' in action:action['comp']=str(action['comp'])
            if 'offer_id' in action:action['offer_id']=action['offer_id'].replace('P1-','O')
            if 'valid_until_round' in action:action['valid_until_cycle']=action.pop('valid_until_round')
            scripts[event['agent_id']][str(log['round_idx'])]=action
    files.append(save('guide-cut85',preset('cut_85'),scripts,8))
    files.append(save('budget-block',preset('tight_budget_100'),{
        'E':{'1':sell('B',2,'4')},'B':{'2':accept('E'),'4':accept('D')},'D':{'3':sell('B',1,'6')}
    },7))
    files.append(save('paid-received',preset('normal_100'),{
        'E':{'1':sell('C',2,'8')},'C':{'2':accept('E'),'3':sell('A',1,'5')},'A':{'4':accept('C')}
    },7))
    files.append(save('late-chain',preset('normal_100'),{
        'E':{'1':sell('A',1,'2'),'3':{'action':'reject','offer_from':'A','reason':'主动拒绝修订条款'},
             '4':sell('A',1,'1'),'7':sell('A',1,'0.5')},
        'A':{'2':{'action':'counter','offer_from':'E','direction':'buy','qty':1,'comp':'0.5','reason':'提出反报价'},'8':accept('E')}
    },11))
    print(json.dumps({'scenarios':files},ensure_ascii=False))
