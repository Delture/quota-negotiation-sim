"""Remaining normal-entry desktop fixtures: CSV, exact preview, unknown/negative values and legacy."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from ui_native_acceptance import run


def exercise(ui):
    ui.wait('!!window.NegoWorkbench')
    sid=ui.create_preset(2,cycles=2)
    ui.click('#new-scenario')
    ui.inject_file('two_firm.csv',(ROOT/'scenarios/two_firm.csv').read_text(encoding='utf-8'))
    ui.wait('document.querySelector("#notice").textContent.includes("two_firm.csv")')
    old=ui.state().get('session_id')
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id!=='+json.dumps(old))
    ui.click('#run-start')
    ui.wait('document.querySelector("#run-status").textContent==="已完成"')
    csv_id=ui.state()['session_id'];ui.export('json','csv-import-run');ui.capture('csv-normal-entry')
    paid_id=ui.import_scene('acceptance-paid-received.json')
    paid=ui.export('json','paid-received-run')
    assert [paid['session']['metrics']['agents']['C'][k] for k in ('comp_paid','comp_received','net_transfer')]==['8.00','5.00','3.00']
    ui.fill('#agent-search','C');ui.click('#agent-list .agent-row button')
    ui.evaluate('document.querySelector(".numbers").open=true;document.querySelector("#metric-table").scrollIntoView({block:"center"});return true;')
    ui.capture('paid-eight-received-five-net-three')
    # A read-only preview through the normal form must not change authoritative data.
    before=ui.fetch('/api/v2/sessions/'+paid_id)
    ui.click('#preview-open');ui.fill('#preview-buyer','A','change');ui.fill('#preview-seller','E','change')
    ui.fill('#preview-qty',1);ui.fill('#preview-comp','0.50');ui.click('#preview-evaluate')
    ui.wait('document.querySelector("#preview-result").textContent.includes("预测")');ui.capture('read-only-terms-preview')
    after=ui.fetch('/api/v2/sessions/'+paid_id)
    assert before['state']==after['state'] and before['last_seq']==after['last_seq']
    ui.click('#preview-dialog .dialog-header button')
    # Invalid import does not create a partial session; correcting it uses the same entry.
    ui.click('#new-scenario')
    config=json.loads((ROOT/'scenarios/two_firm.json').read_text(encoding='utf-8'))
    config['agents'][0]['B']='NaN'
    ui.inject_file('invalid-budget.json',json.dumps(config,ensure_ascii=False))
    ui.wait('document.querySelector("#notice").textContent.includes("invalid-budget.json")')
    prior=len(ui.fetch('/api/v2/sessions')['sessions'])
    ui.click('#config-validate');ui.wait('document.querySelector("#validation-result").textContent.includes("agents[0].B")')
    assert ui.evaluate('document.querySelector("#config-create").disabled')
    assert len(ui.fetch('/api/v2/sessions')['sessions'])==prior
    ui.capture('invalid-field-localized')
    # Negative bill plus a long enterprise name are genuine model state.
    from scenario import preset,normalize
    config=preset('normal_100');config['name']='负账单与长名称核验';config['resource']['delivery_slot']='different_slot'
    config['agents'][0]['name']='长名称企业：精密装备与复合材料生产协同部门（合成实验）'*4
    config['run'].update(cycle_limit=4,interval_ms=100)
    for a in config['agents']:a['policy']={'kind':'manual'}
    config['agents'][4]['policy']={'kind':'scripted','actions':{'1':{'action':'offer','to_id':'A','direction':'sell','qty':4,'comp':'40.00'}}}
    config['agents'][0]['policy']={'kind':'scripted','actions':{'2':{'action':'accept','offer_from':'E'}}}
    ui.inject_file('negative-longname.json',json.dumps(normalize(config),ensure_ascii=False))
    ui.wait('document.querySelector("#config-name").value==="负账单与长名称核验"')
    old=ui.state().get('session_id')
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id!=='+json.dumps(old))
    ui.click('#run-start')
    ui.wait('document.querySelector("#run-status").textContent==="已完成"')
    negative=ui.export('json','negative-bill')
    assert negative['session']['metrics']['agents']['E']['bill']=='-8.00'
    ui.fill('#agent-search','E');ui.click('#agent-list .agent-row button')
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;');ui.capture('negative-bill-three-charts')
    ui.click('#nav-experiments');ui.fill('#compare-left',paid_id,'change');ui.fill('#compare-right',negative['session']['id'],'change');ui.click('#compare-run')
    ui.wait('document.querySelector("#comparison-result").textContent.includes("口径不兼容")')
    ui.capture('incompatible-delivery-slots')
    # Read old data through the delivered normal history entrance, not v2 migration.
    legacy=ui.evidence/'legacy-fixture.db'
    from market import MarketEnv
    from baselines import RuleAgentPool,get_round_orders
    import db
    env=MarketEnv('cut_85');pool=RuleAgentPool();rid=db.create_run(legacy,{'protocol_version':'legacy_v1','scenario':'cut_85','mode':'rule'})
    for order in get_round_orders(0):db.save_round(legacy,rid,env.step(pool.decide_round({a:env.get_agent_view(a) for a in order}),order))
    db.save_period_snapshot(legacy,rid,env.snapshot())
    import hashlib
    legacy_hash=hashlib.sha256(legacy.read_bytes()).hexdigest()
    ui.fill('#legacy-path',str(legacy));ui.click('#legacy-list')
    ui.wait('document.querySelector("#legacy-run")?.children.length>0 && !document.querySelector("#legacy-export").disabled')
    ui.evaluate('window.__testExport=null;return true;')
    ui.click('#legacy-export');ui.wait('window.__testExport!==null')
    text=ui.evaluate('window.__testExport.text')
    target=ui.evidence/'legacy-offline.html';target.write_text(text,encoding='utf-8')
    assert 'legacy_v1' in text and hashlib.sha256(legacy.read_bytes()).hexdigest()==legacy_hash
    ui.capture('legacy-read-only-normal-entry')
    return {'csv_session':csv_id,'paid_received_session':paid_id,'negative_bill_session':negative['session']['id'],
            'legacy_source_sha256':legacy_hash,'legacy_export':str(target),'invalid_import_no_partial_session':True,'preview_no_mutation':True}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exe',required=True);p.add_argument('--runtime-root',required=True);p.add_argument('--evidence-dir',required=True);p.add_argument('--replay')
    args=p.parse_args()
    print(json.dumps(run(args,exercise_fn=exercise),ensure_ascii=False,indent=2))
