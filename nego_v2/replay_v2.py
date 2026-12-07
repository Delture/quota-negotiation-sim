"""Exact export uses stored metric projections and the same UI as the live workbench."""
import csv
import io
import json
from pathlib import Path
import sys
from nego_v2 import projections
from nego_v2.comparison import welfare_reference
from nego_v2.references import remaining_opportunities
from nego_v2.model_gateway import summarize_costs
from nego_v2.storage_v2 import dumps


def assets():
    root=Path(sys.executable).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent.parent
    return root/'web'


def collect(store,sid,principal,until_seq=None):
    # A coherent export snapshot: no concurrent cycle can change its event boundary.
    with store.lock:
        snap=store.get(sid,until_seq)
        end=until_seq if until_seq is not None else snap['last_seq']
        # An exported historical view cannot carry latest state metadata or
        # future events, costs, snapshots and chart samples.
        if until_seq is not None:
            snap.update(last_seq=end,latest_seq=end,latest_cycle=snap['state']['cycle'],
                        committed_state_version=snap['state']['state_version'],status='historical',reason=None)
        timestamp=store.event(sid,end)['timestamp']
        result={'format_version':'nego_replay_v2','authority':'committed_state_deltas',
                'session':projections.snapshot(snap,principal),'events':[],'series':[],
                'committed_state_version':snap['committed_state_version'],'metrics_version':snap['metrics']['metrics_version'],
                'read_range':{'from_seq':snap.get('initial_seq',1),'to_seq':snap['last_seq']},'next_cursor':snap['last_seq'],
                'initial_seq':snap.get('initial_seq',1),'view_version':'cursor_view_v1.1'}
        if principal['role']=='observer':
            result['reference']=welfare_reference(snap['config'])
            result['reference_cursor_seq']=snap['last_seq']
            result['reference_scope']='静态模型福利松弛上界；不是此游标下的可达协议方案'
            result['diagnostics']=[{'cursor_seq':snap['last_seq'],'reference_cursor_seq':snap['last_seq'],
                'state_version':snap['state']['state_version'],'reference':result['reference'],
                'opportunities':remaining_opportunities(snap['config'],snap['state'],max_pairs=100),
                'scope':'仅导出最终游标的有界双边机会诊断；其他历史状态需独立复算，不套用此结果'}]
        for row in store.conn.execute('SELECT data FROM v2_events WHERE session_id=? AND seq<=? ORDER BY seq',(sid,end)):
            event=projections.event(json.loads(row[0]),principal)
            if event is not None: result['events'].append(event)
        for row in store.conn.execute('SELECT agent_id,data FROM v2_samples WHERE session_id=? AND seq<=? ORDER BY seq,agent_id',(sid,end)):
            if principal['role']=='observer' or row['agent_id']==principal['agent_id']:
                result['series'].append(json.loads(row['data']))
        result['attempts']=projections.calls_at(projections.calls(store.calls(sid),principal),timestamp) if until_seq is not None else projections.calls(store.calls(sid),principal)
        result['cost_summary']=summarize_costs(result['attempts'])
        result['call_summary']=result['cost_summary']
        keys={(a.get('owner_kind','unknown'),a.get('owner_id')) for a in result['attempts']}
        keys.update(('negotiation',a['id']) for a in snap['config']['agents'] if principal['role']=='observer' or a['id']==principal['agent_id'])
        result['cost_summaries_by_owner']={f'{kind}:{owner}':summarize_costs([a for a in result['attempts'] if a.get('owner_kind')==kind and a.get('owner_id')==owner]) for kind,owner in keys}
        # Store exact server summaries at request-state changes, rather than let
        # the browser recompute decimal money or copy final charges into history.
        result['cost_timeline']=[]
        result['cost_timeline_version']='cost_known_at_v1'
        previous=None
        for event in result['events']:
            stamp=event['timestamp']
            values=projections.calls_at(result['attempts'],stamp)
            signature=tuple((a['call_attempt_id'],a.get('ended_at'),a.get('cost_updated_at'),
                             a.get('cost_version'),a.get('cost_status'),a.get('amount'),a.get('currency'),
                             a.get('cost_source'),a.get('pricing_version'),a.get('cost_reason')) for a in values)
            if signature==previous:
                continue
            result['cost_timeline'].append({'event_seq':event['seq'],'summary':summarize_costs(values),
                'by_owner':{f'{kind}:{owner}':summarize_costs([a for a in values if a.get('owner_kind')==kind and a.get('owner_id')==owner]) for kind,owner in keys}})
            previous=signature
        result['snapshots']=[]
        for boundary in store.conn.execute("SELECT seq FROM v2_events WHERE session_id=? AND seq<=? AND type IN ('initial','cycle_end','trade') ORDER BY seq",(sid,end)):
            view=projections.snapshot(store.get(sid,boundary['seq']),principal)
            result['snapshots'].append({'seq':boundary['seq'],'event_seq':boundary['seq'],'state':view['state'],'metrics':view['metrics'],
                                        'model_bindings':view.get('model_bindings',{}),'mixed_configuration':view.get('mixed_configuration',False)})
        # Keep original authorized capsules for independent reproduction; do not
        # eagerly rebuild every candidate set in a 100-firm history export.
        result['decision_evidence_mode']='original_capsules_and_audits; trusted_rebuild_requires_matching_backend'
        from nego_v2.workbench import overview
        result['overviews']=[overview(store,sid,principal,end)]
        return result


def render(data,format):
    if format=='json': return dumps(data).encode('utf-8'),'application/json'
    if format=='csv':
        stream=io.StringIO(newline='')
        fields=['session_id','agent_id','cycle','event_seq','sample_kind','state_version','timestamp','quota','d','m','shortage',
                'base_charge','comp_paid','comp_received','net_transfer','bill','B','budget_headroom','utility','utility_gain',
                'baseline_id','baseline_utility','resource_id','delivery_slot','resource_unit','money_unit','utility_unit','metrics_version','model_version',
                'quantity_quantum','energy_kwh','initial_energy','hard_min_energy','target_energy','max_energy','shortage_kwh',
                'delivery_start','delivery_end','timezone','budget_basis']
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader()
        for point in data['series']:
            # Defuse spreadsheet formula interpretation without altering decimal numbers.
            clean={k:("'"+v if isinstance(v,str) and v.startswith(('=','+','@')) else v) for k,v in point.items()}
            writer.writerow(clean)
        return ('\ufeff'+stream.getvalue()).encode('utf-8'),'text/csv'
    if format!='html': raise ValueError('unknown_export_format')
    root=assets()
    html=(root/'v2.html').read_text(encoding='utf-8')
    css=(root/'v2.css').read_text(encoding='utf-8')
    js=(root/'v2.js').read_text(encoding='utf-8')
    data_text=dumps(data).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    import re
    html=re.sub(r'<link\b[^>]*href=["\']/static/v2\.css["\'][^>]*>',lambda _: '<style>'+css+'</style>',html)
    html=re.sub(r'<script\b[^>]*src=["\']/static/v2\.js["\'][^>]*>\s*</script>',
                lambda _: '<script>window.__NEGO_REPLAY__='+data_text+';</script><script>'+js.replace('</script','<\\/script')+'</script>',html)
    return html.encode('utf-8'),'text/html'
