"""Independently reconstruct every exported account sample from initial config and trades.

Does not import the application evaluator: it verifies its saved projections.
"""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))


def verify(data):
    config=data['session']['config']
    agents={a['id']:a for a in config['agents']}
    if any('B' not in a for a in agents.values()):
        raise ValueError('Full conservation verification requires an authorized observer export')
    D=Decimal
    fee=D(config['money']['base_fee'])
    accounts={aid:{'quota':a['initial_quota'],'comp_paid':D(0),'comp_received':D(0)} for aid,a in agents.items()}
    def compute(aid):
        a,s=agents[aid],accounts[aid]
        q=s['quota'];net=s['comp_paid']-s['comp_received'];base=fee*q;bill=base+net
        utility=D(a['a'])*min(q,a['m'])+D(a['b'])*max(q-a['m'],0)-D(a['h'])*max(a['m']-q,0)-bill
        return dict(quota=q,shortage=max(0,a['m']-q),base_charge=base,net_transfer=net,bill=bill,
                    utility=utility,comp_paid=s['comp_paid'],comp_received=s['comp_received'],budget_headroom=D(a['B'])-bill)
    baseline={aid:compute(aid)['utility'] for aid in agents}
    points={}
    for point in data['series']:
        key=(point['agent_id'],point['event_seq'])
        if key in points: raise AssertionError('duplicate sample key')
        points[key]=point
    verified=set();trades=0;last_seq=0;last_cycle=0
    for event in data['events']:
        assert event['seq']>last_seq,'event order'
        last_seq=event['seq']
        if event['type']=='trade':
            p=event['payload'];buyer,seller=p['buyer_id'],p['seller_id']
            assert type(p['qty']) is int and p['qty']>0
            for aid in (buyer,seller):
                for key,value in compute(aid).items():
                    assert D(p['before'][aid][key])==D(value),(aid,key,'before')
            accounts[buyer]['quota']+=p['qty'];accounts[seller]['quota']-=p['qty']
            accounts[buyer]['comp_paid']+=D(p['comp']);accounts[seller]['comp_received']+=D(p['comp'])
            for aid in (buyer,seller):
                for key,value in compute(aid).items():
                    assert D(p['after'][aid][key])==D(value),(aid,key,'after')
                delta=compute(aid)['utility']-D(p['before'][aid]['utility'])
                assert delta==D(p['delta_utility'][aid]) and delta>=0
            trades+=1
        if event['type'] in ('initial','trade','cycle_end'):
            sampled=agents if event['type']!='trade' else event['payload']['after']
            for aid in sampled:
                key=(aid,event['seq']);point=points[key];row=compute(aid)
                for field,value in row.items():
                    assert D(point[field])==D(value),(event['seq'],aid,field,point[field],str(value))
                assert D(point['baseline_utility'])==baseline[aid]
                assert D(point['utility_gain'])==row['utility']-baseline[aid]
                assert 0<=row['quota']<=agents[aid]['d'] and row['budget_headroom']>=0
                verified.add(key)
            assert sum(a['quota'] for a in accounts.values())+config['resource']['public_pool']==config['resource']['total_supply']
            assert sum(a['comp_paid']-a['comp_received'] for a in accounts.values())==0
        if event['type']=='cycle_end':
            assert event['cycle']==last_cycle+1
            last_cycle=event['cycle']
    assert len(verified)==len(points),'unexplained samples'
    for aid in agents:
        for key,value in compute(aid).items():
            assert D(data['session']['metrics']['agents'][aid][key])==D(value)
    assert trades==data['session']['state']['trade_count']
    return {'session_id':data['session']['id'],'verified':True,'cycles':last_cycle,'trades':trades,
            'metric_points':len(points),'events':len(data['events']),'independent_decimal_recomputation':True}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export',type=Path)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    result=verify(json.loads(args.export.read_text(encoding='utf-8-sig')))
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.report:
        from nego_v2.runtime_paths import RuntimePaths
        paths=RuntimePaths.create().activate()
        target=paths.checked(args.report)
        paths.directory(target.parent)
        target.write_text(text+'\n',encoding='utf-8')
    print(text)
