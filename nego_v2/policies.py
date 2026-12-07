"""Policies consume the same authorized frozen view; no opponent private parameters."""
from copy import deepcopy
from decimal import Decimal
from nego_v2.evaluation import agent_metrics, number
from nego_v2.model_gateway import parse_json
from nego_v2.electricity import active as is_energy, precise_decimal


def agent_view(config,state,aid):
    agent=next(a for a in config['agents'] if a['id']==aid)
    own=agent_metrics(config,agent,state['accounts'][aid])
    # A full-scenario baseline hash changes when an opponent's private parameters
    # change. It is audit metadata, not information available to this enterprise.
    own.pop('baseline_id',None)
    result = dict(public=dict(cycle=state['cycle']+1,state_version=state['state_version'],generation=state['generation'],
                            quotas={k:v['quota'] for k,v in state['accounts'].items()},
                            names={a['id']:a['name'] for a in config['agents']},resource=config['resource'],money=config['money'],
                            protocol_version=config['protocol_version'],offer_ttl=config['run']['offer_ttl'],
                            max_chain_messages=config['run'].get('max_chain_messages',8)),
                private={**deepcopy(agent),**own},
                inbox=[deepcopy(o) for o in state['offers'].values() if o['to_id']==aid],
                outbox=[deepcopy(o) for o in state['offers'].values() if o['from_id']==aid])
    if is_energy(config):
        result['public'].update(model_version=config['model_version'], quantity_encoding=config['quantity_encoding'],
                                quantity_instruction='qty为整数格点；quantity_kwh=qty×quantity_quantum，所有电量显示必须换算')
    return result


@precise_decimal
def own_effect(view,direction,qty,comp):
    p=view['private']
    sign=1 if direction=='buy' else -1
    quota=p['quota']+sign*qty
    paid=Decimal(p['comp_paid'])+(Decimal(comp) if sign==1 else 0)
    received=Decimal(p['comp_received'])+(Decimal(comp) if sign==-1 else 0)
    config={'resource':view['public']['resource'],'money':view['public']['money'],
            'model_version':view['public'].get('model_version', 'piecewise_v2'),'utility_unit':p['utility_unit'],'id':'policy'}
    after=agent_metrics(config,p,dict(quota=quota,comp_paid=str(paid),comp_received=str(received)))
    ok=p.get('hard_min_quota',0)<=quota<=p['d'] and Decimal(after['bill'])<=Decimal(p['B']) and Decimal(after['utility'])>=Decimal(p['utility'])
    return ok,after


@precise_decimal
def rule_action(view, mock=False):
    p,public=view['private'],view['public']
    cycle=public['cycle']
    for offer in sorted(view['inbox'],key=lambda x:x['offer_id']):
        if not offer['created_cycle']<cycle<=offer['valid_until_cycle']: continue
        direction='sell' if offer['direction']=='buy' else 'buy'
        ok,after=own_effect(view,direction,offer['qty'],offer['comp'])
        if ok:
            return dict(action='accept',offer_id=offer['offer_id'],reason='按当前可见账本，条款满足本企业预算及收益要求')
        _,zero=own_effect(view,direction,offer['qty'],'0')
        gain=Decimal(zero['utility'])-Decimal(p['utility'])
        if direction=='buy':
            comp=min(gain,Decimal(p['B'])-Decimal(zero['bill']),Decimal(public['money']['max_comp_per_unit'])*offer['qty'])
            comp=max(Decimal(0),comp/2)
        else:
            comp=max(Decimal(0),-gain)
        comp=number(comp,{'money':public['money']})
        feasible,_=own_effect(view,direction,offer['qty'],comp)
        if feasible and comp!=offer['comp']:
            return dict(action='counter',offer_id=offer['offer_id'],direction=direction,qty=offer['qty'],comp=comp,
                        reason='依据自身预算与模型收益提出修订条款')
        return dict(action='reject',offer_id=offer['offer_id'],reason='自身可行范围不足，拒绝此报价')
    if view['outbox']:
        return dict(action='pass',reason='等待已发出报价回应')
    ids=sorted(public['quotas'])
    peers=[i for i in ids if i!=p['id']]
    if not peers:
        return dict(action='pass',reason='单企业无交易对手')
    # Public quotas plus own targets determine initiative, not privileged optimizer output.
    selling=p['quota']>p['m']
    if not selling and p['quota']>=p['d']:
        return dict(action='pass',reason='当前配额已达需求')
    direction='sell' if selling else 'buy'
    peers.sort(key=lambda i:(public['quotas'][i] if selling else -public['quotas'][i],i))
    peer=peers[((cycle-1)//2+(ids.index(p['id']) if mock else 0))%len(peers)]
    qty=min(2,p['quota']-p['m']) if selling else min(2,p['d']-p['quota'])
    _,zero=own_effect(view,direction,qty,'0')
    gain=Decimal(zero['utility'])-Decimal(p['utility'])
    if selling:
        comp=max(Decimal(0),-gain)+qty*Decimal('1')
    else:
        comp=max(Decimal(0),min(gain,Decimal(p['B'])-Decimal(zero['bill']))/2)
    comp=number(comp,{'money':public['money']})
    ok,_=own_effect(view,direction,qty,comp)
    if not ok:
        return dict(action='pass',reason='当前自身约束下无可行主动条款')
    return dict(action='offer',to_id=peer,direction=direction,qty=qty,comp=comp,
                reason='依据公开配额和本企业边际价值提出协商条款')


def parse_action(text):
    result=parse_json(text)
    kind=result.get('action')
    fields={'action','from_id','reason','observed_state_version','generation','action_id'}
    if kind in ('offer','counter'):
        fields|={'to_id','direction','qty','quantity_kwh','comp','offer_id','ttl_cycles','valid_until_cycle'}
        if (type(result.get('qty')) is not int and not isinstance(result.get('quantity_kwh'),str)) or not isinstance(result.get('comp'),str):
            raise ValueError('qty须为整数格点，电量模型也可用quantity_kwh十进制字符串；comp须为十进制字符串')
    elif kind in ('accept','reject'):
        fields|={'offer_id','to_id'}
        if not isinstance(result.get('offer_id'),str): raise ValueError('offer_id required')
    elif kind!='pass':
        raise ValueError('invalid action')
    if set(result)-fields: raise ValueError('unknown action fields')
    return result


SYSTEM_PROMPT='''你是配额协商企业。只使用收到的公开市场信息和自己的私有参数。每周期输出一个JSON动作。
action为offer/counter/accept/reject/pass。offer填to_id、direction(buy/sell)、qty正整数、comp十进制字符串总补偿；counter另填收到的offer_id。
当public.model_version=electricity_single_slot_v1时，qty表示整数格点而不是kWh：kWh=qty×resource.quantity_quantum；也可仅填quantity_kwh十进制字符串电量，必须为粒度整数倍。其他模型禁止quantity_kwh。
电量场景m是软目标，hard_min_quota为不得违反的硬保底。CNY补偿是在当前配额基础电费之外的转移，预算约束预计净账单而非现金流。公共池保留不交易。
accept/reject引用收到的offer_id。reason是可公开给对方的简短声明，不能泄露私有参数。
这是连续协议，没有第五周期截止；新报价下一周期可回应，有效期包含末周期。m是软保产线。
模型收益U不是实际利润。以自身预算合法、逐笔收益不降为依据。只输出动作，不调用工具。'''
