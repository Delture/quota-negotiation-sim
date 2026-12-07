"""Actual WebView observer-to-enterprise authorization and offline replay.

Create and run a synthetic energy scenario via UI. The page itself obtains one
enterprise capability from the existing /tokens endpoint and performs the
normal query-token handshake by fetch, then reloads the bare URL. No capability
is returned to Python, inserted in navigation history, or written to evidence.
The application's normal HttpOnly session cookie uses its workspace profile.
Only authorized projected exports are saved. No real model or remote key is used.
"""
import argparse
from copy import deepcopy
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run

OWN='A'
OTHER='B'
# These values are public test canaries, never real business inputs or secrets.
CANARIES=['9876.54','2.1234','0.2345','PRIVATE_SOURCE_B_ONLY_G12']
PRIVATE_FIELDS={'budget_cny','B','hard_min_energy','target_energy','max_energy','initial_energy',
                'value_before_target_per_kwh','value_after_target_per_kwh','shortfall_penalty_per_kwh',
                'a','b','h','d','m','hard_min_quota','utility_gain','baseline_utility','budget_headroom',
                'base_charge','comp_paid','comp_received','net_transfer','shortage_kwh'}


def save(ui,name,data):
    target=ui.evidence/name
    target.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    return str(target)


def scenario():
    config=json.loads((ROOT/'scenarios/electricity-2.json').read_text(encoding='utf-8'))
    config['name']='G1.2企业权限与游标合成验收'
    config['run'].update(cycle_limit=16,interval_ms=0)
    config['agents'][0]['budget_cny']='1234.56'
    config['agents'][1].update(budget_cny=CANARIES[0],value_before_target_per_kwh=CANARIES[1],
                                value_after_target_per_kwh=CANARIES[2])
    config['provenance']['field_sources']['agents.economics']['source']=CANARIES[3]
    return config


def ready(ui,offline=False):
    ui.wait('!!window.NegoWorkbench && document.readyState==="complete"')
    label='离线回放' if offline else '已连接'
    ui.wait('document.querySelector("#connection-status").textContent.includes('+json.dumps(label)+')')
    ui.evaluate('window.__permissionErrors=[];window.addEventListener("error",e=>window.__permissionErrors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__permissionErrors.push(String(e.reason)));return true;')


def close_dialog(ui,dialog):
    if ui.evaluate('document.querySelector('+json.dumps(dialog)+').open'):
        ui.click(dialog+' .dialog-header button')


def inspect_projection(data,cursor=None):
    """Structural privacy assertions; canaries supplement rather than replace them."""
    assert not any(value in json.dumps(data,ensure_ascii=False) for value in CANARIES),'counterparty canary present'
    snap=data.get('session',data)
    assert snap['authorization']['role']=='agent' and snap['authorization']['agent_id']==OWN
    agents={row['id']:row for row in snap['config']['agents']}
    assert agents[OWN]['budget_cny']=='1234.56'
    assert set(agents[OTHER])=={'id','name'},set(agents[OTHER])
    assert not any(key in snap['config'] for key in ('sources','provenance','intake'))

    def metrics_and_state(value):
        other=value['metrics']['agents'][OTHER]
        assert not (PRIVATE_FIELDS & set(other)),sorted(PRIVATE_FIELDS & set(other))
        for key in ('bill','utility','shortage'):
            assert other.get(key) is None,(key,other.get(key))
        assert 'policy_state' not in value['state']
        assert set(value['state']['accounts'][OTHER])=={'quota'}
        assert not any(key in value['metrics']['summary'] for key in ('welfare','utility_gain','shortage','shortage_kwh','target_met_count'))

    metrics_and_state(snap)
    if 'session' in data:
        assert 'reference' not in data and 'diagnostics' not in data
        assert all(row['agent_id']==OWN for row in data['series'])
        for row in data.get('snapshots',[]):metrics_and_state(row)
        for event in data['events']:
            if event['type']=='reply_received':assert event['actor_id']==OWN
            if event['type']=='trade':
                for key in ('before','after','accounts_after','delta_utility'):
                    assert set(event['payload'].get(key,{}))<={OWN}
        for row in data.get('overviews',[]):
            for allocation in row.get('allocations',[]):
                if allocation['id']!=OWN:assert not (PRIVATE_FIELDS & set(allocation))
        if cursor is not None:
            assert data['session']['last_seq']==cursor and data['read_range']['to_seq']==cursor
            assert all(event['seq']<=cursor for event in data['events'])
            assert all(point['event_seq']<=cursor for point in data['series'])
            assert all(row['seq']<=cursor for row in data.get('snapshots',[]))
            assert all(row['cursor_seq']<=cursor for row in data.get('overviews',[]))
    return {'role':'agent','own_private_retained':True,'counterparty_private_absent':True,
            'global_private_totals_absent':True,'cursor':cursor}


def inspect_dom(ui,label):
    # Return only booleans/counts, never capture the page or capability as text.
    result=ui.evaluate('''const needles='''+json.dumps(CANARIES)+''';
      const all=[...document.querySelectorAll('*')];
      const text=all.map(e=>[e.textContent,e.value,e.getAttribute('title'),e.getAttribute('aria-label')].filter(v=>typeof v==='string').join('\\n')).join('\\n');
      return {canaries_absent:needles.every(v=>!text.includes(v)),bare_navigation:!location.search.includes('token'),
        title_count:document.querySelectorAll('[title],svg title,[aria-label]').length,
        own_only_label:document.querySelector('#allocation-results').textContent.includes('仅本人私有值')};''')
    assert result['canaries_absent'] and result['bare_navigation'],result
    assert result['own_only_label'],result
    ui.note('permission_dom_check',label=label,**result)
    return result


def export_projected(ui,format,label,cursor):
    ui.evaluate('window.__permissionExport=null;if(!window.__permissionBlobURL){window.__permissionBlobURL=URL.createObjectURL.bind(URL);URL.createObjectURL=(blob)=>{blob.text().then(text=>window.__permissionExport={text,type:blob.type});return window.__permissionBlobURL(blob)}};return true;')
    ui.click('#export-'+format)
    ui.wait('window.__permissionExport!==null',90)
    blob=ui.evaluate('window.__permissionExport')
    raw=blob['text']
    assert not any(value in raw for value in CANARIES),'counterparty canary in export'
    if format=='json':
        data=json.loads(raw);inspect_projection(data,cursor)
    elif format=='csv':
        rows=list(csv.DictReader(io.StringIO(raw.lstrip('\ufeff'))))
        assert rows and all(row['agent_id']==OWN and int(row['event_seq'])<=cursor for row in rows)
        data={'rows':len(rows),'only_own_samples':True}
    else:
        match=re.search(r'window\.__NEGO_REPLAY__=(.*?);</script>',raw,re.S)
        assert match,'offline export missing embedded data'
        data=json.loads(match.group(1));inspect_projection(data,cursor)
    target=ui.evidence/(label+'.'+format)
    target.write_text(raw,encoding='utf-8')
    ui.note('permission_export',format=format,cursor=cursor,path=str(target),
            sha256=hashlib.sha256(raw.encode('utf-8')).hexdigest())
    return data,target


def select_trade(ui,seq):
    ui.checked('#event-selected-only',False)
    ui.fill('#event-kind','trade','change')
    selector='[...document.querySelectorAll("#event-list .event-row")].find(e=>e.querySelector(".event-seq")?.textContent.endsWith("#'+str(seq)+'"))'
    ui.wait('!!'+selector)
    ui.evaluate('const e='+selector+';e.scrollIntoView({block:"center"});e.click();return true;')
    ui.wait('window.NegoWorkbench.getState().cursor==='+str(seq)+' && window.NegoWorkbench.getState().event_seq==='+str(seq))
    ui.wait('document.querySelector("#event-detail .trade-terms")!==null')
    ui.note('permission_trade_cursor',event_seq=seq)


def first_launch(ui):
    ready(ui)
    if not ui.evaluate('document.querySelector("#scenario-dialog").open'):ui.click('#new-scenario')
    config=scenario();ui.inject_file('g12-permission-synthetic.json',json.dumps(config,ensure_ascii=False))
    ui.wait('document.querySelector("#config-name").value==='+json.dumps(config['name']))
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id && !document.querySelector("#scenario-dialog").open')
    sid=ui.state()['session_id']
    ui.click('#run-start');ui.wait('document.querySelector("#run-status").textContent==="已完成"',120)
    full=ui.fetch('/api/v2/sessions/'+sid)
    assert full['state']['trade_count']>0
    events=ui.fetch('/api/v2/sessions/'+sid+'/events?limit=500')['events']
    trade=next(e for e in events if e['type']=='trade')
    seq=trade['seq'];assert seq<full['last_seq']
    assert all(value in json.dumps(full,ensure_ascii=False) for value in CANARIES)
    ui.note('permission_observer_created_and_ran',session_id=sid,cycle=full['state']['cycle'],
            trades=full['state']['trade_count'],observer_sees_both=True)

    # Capability lives only inside this asynchronous page closure. Query-token
    # handshake sets the real HttpOnly cookie without navigating a token URL.
    ui.evaluate('''return (async()=>{
      const response=await fetch('/api/v2/sessions/'''+sid+'''/tokens',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({agent_id:'A'})});
      if(!response.ok)throw Error('enterprise capability request failed');
      const grant=await response.json();if(grant.role!=='agent'||grant.agent_id!=='A')throw Error('wrong enterprise capability');
      const handoff=await fetch('/?token='+encodeURIComponent(grant.token),{credentials:'same-origin',cache:'no-store'});
      if(!handoff.ok)throw Error('enterprise cookie handshake failed');
      setTimeout(()=>location.replace('/'),30);return true;})()''')
    ui.wait('location.search==="" && window.NegoWorkbench?.getState().session_id==='+json.dumps(sid))
    # The first condition can still be satisfied by the old document, so also
    # require a fresh authenticated runtime response and projected UI focus.
    ui.wait('return fetch("/api/v2/runtime",{credentials:"same-origin"}).then(r=>r.json()).then(r=>r.authorization?.role==="agent"&&r.authorization?.agent_id==="A")')
    ready(ui)
    ui.wait('document.querySelector("#allocation-results").textContent.includes("仅本人私有值")')
    ready(ui)
    projected=ui.fetch('/api/v2/sessions/'+sid)
    privacy=inspect_projection(projected)
    ui.note('permission_enterprise_handshake',role='agent',agent_id=OWN,token_logged=False)
    dom_initial=inspect_dom(ui,'enterprise_initial')
    denied=ui.evaluate('''return (async()=>{
      const paths=['/api/v2/sessions/'''+sid+'''/series?agent_id=B','/api/v2/sessions/'''+sid+'''/diagnostics','/api/v2/sessions/'''+sid+'''/reference','/api/v2/connections'];
      return Promise.all(paths.map(async path=>({scope:path.split('/').at(-1),status:(await fetch(path,{credentials:'same-origin'})).status})));})()''')
    assert all(row['status']==403 for row in denied),denied
    ui.note('permission_private_routes_denied',checks=denied)

    select_trade(ui,seq)
    detail=ui.evaluate('document.querySelector("#event-detail").textContent')
    assert 'kWh' in detail and '交易前' in detail and '交易后' in detail
    assert not any(value in detail for value in CANARIES)
    # Click the actual candidate evidence entrance, which may include the
    # enterprise's own decision but must not expose the counterparty capsule.
    ui.click('#event-detail .decision-evidence button')
    ui.wait('!document.querySelector("#event-detail .decision-evidence button")')
    ui.click('#view-allocation')
    ui.wait('!document.querySelector("#allocation-panel").hidden')
    dom_trade=inspect_dom(ui,'enterprise_trade_allocation')
    ui.capture('enterprise-trade-allocation-and-evidence')

    # Run the ordinary preview form and intercept only its projected result.
    ui.evaluate('window.__permissionPreview=null;const original=window.fetch.bind(window);window.fetch=async(...args)=>{const response=await original(...args);if(String(args[0]).includes("/preview")&&args[1]?.method==="POST")window.__permissionPreview=await response.clone().json();return response;};return true;')
    ui.click('#preview-open');ui.fill('#preview-buyer',OWN,'change');ui.fill('#preview-seller',OTHER,'change')
    ui.fill('#preview-qty','0.1');ui.fill('#preview-comp','0.01');ui.click('#preview-evaluate')
    ui.wait('window.__permissionPreview!==null && document.querySelector("#preview-result").textContent.includes("对方私有约束未知")')
    prediction=ui.evaluate('window.__permissionPreview')
    assert prediction['preview_scope']=='own_and_public_constraints' and prediction['counterparty_status']=='unknown'
    assert prediction['settlement_status']=='not_submitted'
    for key in ('before','after','accounts_after','delta_utility'):assert set(prediction.get(key,{}))<={OWN}
    assert not any(key in prediction for key in ('compensation_interval','delta_welfare','shortage_before','shortage_after'))
    inspect_dom(ui,'enterprise_preview');ui.capture('enterprise-own-preview-counterparty-unknown')
    close_dialog(ui,'#preview-dialog')

    data,json_path=export_projected(ui,'json','enterprise-trade',seq)
    csv_data,csv_path=export_projected(ui,'csv','enterprise-trade',seq)
    _,html_path=export_projected(ui,'html','enterprise-trade',seq)
    assert data['session']['state']['trade_count']==1
    assert all(event['seq']<=seq for event in data['events']) and data['read_range']['to_seq']<full['last_seq']
    assert not ui.evaluate('window.__permissionErrors')
    result={'passed':True,'session_id':sid,'cursor':seq,'initial_seq':data['initial_seq'],
            'source_latest_seq':full['last_seq'],'source_has_later_events':True,'role':'agent','agent_id':OWN,
            'privacy':privacy,'dom_checks':[dom_initial,dom_trade],'denied_routes':denied,
            'preview_own_only':True,'trade_count_at_cursor':1,'json':str(json_path),'csv':str(csv_path),'html':str(html_path),
            'csv_rows':csv_data['rows'],'token_recorded':False,'normal_workspace_cookie_handshake':True,
            'scope':'one enterprise in a two-enterprise synthetic energy run; no real model requests'}
    save(ui,'enterprise-live-result.json',result)
    return result


def offline_launch(ui,saved):
    ready(ui,offline=True)
    assert ui.state()['session_id']==saved['session_id']
    ui.wait('document.querySelector("#allocation-results").textContent.includes("仅本人私有值")')
    embedded=ui.evaluate('window.__NEGO_REPLAY__')
    inspect_projection(embedded,saved['cursor'])
    assert embedded['session']['state']['trade_count']==1
    assert ui.evaluate('document.querySelector("#run-start").disabled && document.querySelector("#preview-open").disabled')
    ui.click('#view-allocation');inspect_dom(ui,'offline_trade_cursor');ui.capture('enterprise-offline-trade-cursor')
    final_export,_=export_projected(ui,'json','enterprise-offline-same-cursor',saved['cursor'])
    original=json.loads(Path(saved['json']).read_text(encoding='utf-8'))
    assert final_export['session']['state']==original['session']['state']
    assert final_export['session']['metrics']==original['session']['metrics']
    assert final_export['events']==original['events']
    ui.click('#replay-first')
    ui.wait('window.NegoWorkbench.getState().cursor==='+str(saved['initial_seq']))
    initial,_=export_projected(ui,'json','enterprise-offline-initial',saved['initial_seq'])
    assert initial['session']['state']['trade_count']==0
    assert not any(e['type']=='trade' for e in initial['events'])
    assert initial['session']['metrics']['agents'][OWN]['energy_kwh']=='10.0'
    inspect_dom(ui,'offline_initial_cursor');ui.capture('enterprise-offline-initial-no-future')
    assert not ui.evaluate('window.__permissionErrors')
    result={'passed':True,'role':'agent','same_cursor_state_metrics_events_equal':True,
            'initial_has_no_future_trade':True,'private_projection_retained':True,'read_only':True,
            'initial_seq':saved['initial_seq'],'export_cursor':saved['cursor']}
    save(ui,'enterprise-offline-result.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True);parser.add_argument('--evidence-dir',required=True)
    args=parser.parse_args();args.replay=None
    paths=RuntimePaths.create(runtime=args.runtime_root).activate();root=paths.directory(args.evidence_dir)
    if any((root/name).exists() for name in ('live','offline')):raise FileExistsError('Use a fresh evidence directory')
    report={'scope':'enterprise WebView permissions and exported offline cursor','remote_model_requests':0}
    try:
        launch=deepcopy(args);launch.evidence_dir=str(root/'live')
        report['live']=run(launch,first_launch)
        offline=deepcopy(args);offline.evidence_dir=str(root/'offline');offline.replay=report['live']['result']['html']
        report['offline']=run(offline,lambda ui:offline_launch(ui,report['live']['result']))
        report['passed']=all(report[key]['status']=='passed' and report[key]['result']['passed'] for key in ('live','offline'))
    except BaseException:
        report['passed']=False
        raise
    finally:(root/'enterprise-permissions-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'evidence':str(root),'passed':report['passed']},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
