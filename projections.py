"""One authorization projection for live API, replay and export."""
from copy import deepcopy


def check_session(principal,sid):
    if principal['role']=='agent' and principal.get('session_id')!=sid:
        raise PermissionError('forbidden_session')


def snapshot(value,principal):
    check_session(principal,value['id'])
    if principal['role']=='observer': return deepcopy(value)
    result=deepcopy(value)
    aid=principal['agent_id']
    config=result['config']
    config['agents']=[a if a['id']==aid else {'id':a['id'],'name':a['name']} for a in config['agents']]
    config.pop('sources',None)
    config.pop('intake',None)
    # Field-level provenance may identify private valuations or raw source rows.
    config.pop('provenance',None)
    config['run']={k:v for k,v in config['run'].items() if k in ('offer_ttl','cycle_limit')}
    result['state']['accounts']={k:(v if k==aid else {'quota':v['quota']}) for k,v in result['state']['accounts'].items()}
    result['state']['offers']={k:o for k,o in result['state']['offers'].items() if aid in (o['from_id'],o['to_id'])}
    result['state'].pop('policy_state',None)
    result['model_bindings']={key:value for key,value in result.get('model_bindings',{}).items() if key==aid}
    result['metrics']['agents']={k:(v if k==aid else {'id':k,'agent_id':k,'name':v['name'],'quota':v['quota'],
                                                      **({key:v[key] for key in ('energy_kwh','quantity_quantum','resource_unit') if key in v}),
                                                      'shortage':None,'bill':None,'utility':None,'reason':'not_authorized'})
                                  for k,v in result['metrics']['agents'].items()}
    result['metrics']['summary']={k:v for k,v in result['metrics']['summary'].items()
                                  if k in ('trade_count','agent_count','allocated_quota','public_pool','total_supply','allocated_energy_kwh','public_pool_kwh','total_supply_kwh')}
    result['authorization']={'role':'agent','agent_id':aid,'missing_reason':'not_authorized'}
    return result


def evaluation(value,principal,*,preview=False):
    result=deepcopy(value)
    if principal['role']=='observer': return result
    aid=principal['agent_id']
    if aid not in (result.get('buyer_id'),result.get('seller_id')):
        raise PermissionError('forbidden_preview')
    for name in ('before','after','delta_utility','accounts_after'):
        result[name]={k:v for k,v in result.get(name,{}).items() if k==aid}
    result['violations']=[v for v in result.get('violations',[]) if v.get('agent_id') in (None,aid)]
    for key in ('compensation_interval','delta_welfare','welfare_before','welfare_after','shortage_before','shortage_after'):
        result.pop(key,None)
    if 'checks' in result:
        result['checks']={key:value for key,value in result['checks'].items()
                          if key in ('resource_conservation','compensation_conservation','reserved_pool')}
    if preview:
        # An unsubmitted proposal is not an oracle for another enterprise's
        # private budget or value function. Only own/public checks are known.
        result.update(ok=not result['violations'],preview_scope='own_and_public_constraints',
                      counterparty_status='unknown',settlement_status='not_submitted')
        if result['violations']:
            own=result['violations'][0]
            result.update(code=own['code'],message=own['message'])
        else:
            result.update(code='own_checks_passed',message='本人及公开约束校验通过；对方约束未知，须实际提交后统一裁决')
        return result
    # An actual submitted settlement outcome can be known; private diagnostics cannot.
    if not result.get('ok'):
        if result['violations']:
            own=result['violations'][0]
            result.update(code=own['code'],message=own['message'])
        else:
            result.update(code='counterparty_constraint',message='对方约束未通过；具体私有参数不可见')
    return result


def event(value,principal):
    if principal['role']=='observer': return deepcopy(value)
    aid=principal['agent_id']
    if value.get('visibility')!='public' and aid not in value.get('visibility',[]): return None
    result=deepcopy(value)
    payload=result['payload']
    if result['type']=='trade':
        payload=evaluation(payload,principal)
    elif 'evaluation' in payload:
        payload['evaluation']=evaluation(payload['evaluation'],principal)
        payload['code']=payload['evaluation']['code']
        payload['message']=payload['evaluation'].get('message')
    if 'summary' in payload:
        payload['summary']={k:v for k,v in payload['summary'].items() if k in ('trade_count','agent_count','total_supply','allocated_quota','public_pool')}
    result['payload']=payload
    return result


def calls(values,principal):
    if principal['role']=='observer': return deepcopy(values)
    return [deepcopy(v) for v in values if v.get('owner_kind')=='negotiation' and v.get('owner_id')==principal['agent_id']]


def calls_at(values,timestamp):
    """Project responses and separately versioned costs at a historical cursor.

    A response can be known while its invoice is not. Legacy cost versions with
    no trusted effective time are unknown; ended_at is never an invoice date.
    """
    from datetime import datetime
    def instant(value):
        try:
            value=datetime.fromisoformat(value.replace('Z','+00:00'))
            return value if value.tzinfo else None
        except (ValueError,TypeError,AttributeError):return None
    cursor=instant(timestamp)
    cost_fields=('cost_status','amount','currency','cost_source','pricing_version','cost_reason')
    result=[]
    for raw in values:
        started=instant(raw.get('started_at'))
        if cursor is None or started and started>cursor:continue
        item=deepcopy(raw)
        ended=instant(item.get('ended_at'))
        history=[deepcopy(version) for version in raw.get('cost_history',[]) if isinstance(version,dict)
                 and instant(version.get('known_at')) is not None and instant(version['known_at'])<=cursor]
        current={**{key:raw.get(key) for key in cost_fields},'known_at':raw.get('cost_updated_at'),
                 'cost_version':raw.get('cost_version')}
        eligible=history+([current] if instant(current['known_at']) is not None and instant(current['known_at'])<=cursor else [])
        item.pop('known_at',None)
        item.pop('cost_history',None)
        item.pop('cost_updated_at',None)
        item.pop('cost_version',None)
        if not ended or ended>cursor:
            item.update(ended_at=None,result='requesting',status='started',actual_output=None,
                        amount=None,cost_status='unknown',cost_reason='pending_at_cursor',code=None)
            for key in ('input_tokens','output_tokens','total_tokens','cache_read_tokens','cache_write_tokens','cost_source','elapsed_ms','http_status'):
                item[key]=None
            item['currency']=None;item['pricing_version']=None
        elif eligible:
            chosen=max(eligible,key=lambda version:(instant(version['known_at']),version.get('cost_version') or 0))
            item.update({key:chosen.get(key) for key in cost_fields})
            item.update(cost_updated_at=chosen['known_at'],cost_version=chosen.get('cost_version'))
            past=[version for version in history if version!=chosen]
            if past:item['cost_history']=past
        else:
            item.update(amount=None,currency=None,cost_source=None,pricing_version=None,
                        cost_status='unknown',cost_reason='cost_not_known_at_cursor')
        result.append(item)
    return result
