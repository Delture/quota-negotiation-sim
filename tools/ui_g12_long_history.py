"""P01 on a completed 100-agent/1000-cycle benchmark database COPY.

The original must be closed/checkpointed. It is opened immutable and read-only,
then sqlite backup writes a brand-new runtime database inside the workspace.
All UI actions run in the real acceptance WebView; no scenario is run or resumed.
"""
import argparse
from contextlib import closing
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import sys
import time

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run
from ui_g12_energy import ready,choose_session,measure


def sha(path):
    result=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):result.update(block)
    return result.hexdigest()


def closed_source(path):
    # immutable=1 never creates or mutates WAL/SHM. Refuse outstanding WAL, rather
    # than silently ignoring uncheckpointed data or opening the original writable.
    for suffix in ('-wal','-journal'):
        sidecar=Path(str(path)+suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError('Benchmark must be closed and checkpointed first: '+str(sidecar))
    return sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)


def database_record(conn,sid):
    row=conn.execute('SELECT config,state,status,last_seq FROM v2_sessions WHERE id=?',(sid,)).fetchone()
    if row is None:raise ValueError('Benchmark session does not exist: '+sid)
    config,state,status,last_seq=row
    return {'config':json.loads(config),'state':json.loads(state),'status':status,'last_seq':last_seq,
            'events':conn.execute('SELECT count(*) FROM v2_events WHERE session_id=?',(sid,)).fetchone()[0],
            'samples':conn.execute('SELECT count(*) FROM v2_samples WHERE session_id=?',(sid,)).fetchone()[0],
            'calls':conn.execute('SELECT count(*) FROM v2_calls WHERE session_id=?',(sid,)).fetchone()[0]}


def copy_database(paths,summary):
    source=paths.checked(summary['database']);target=paths.checked(paths.runtime/'negotiation-v2.db')
    if not source.is_file():raise FileNotFoundError(source)
    if source==target or any(Path(str(target)+suffix).exists() for suffix in ('','-wal','-shm','-journal','.owner')):
        raise FileExistsError('Use a fresh runtime-root; never replace an existing database')
    if summary.get('status')!='completed' or summary.get('committed_cycles')!=1000 or summary.get('agents')!=100:
        raise ValueError('A completed 100-agent/1000-cycle benchmark summary is required')
    sid=summary['session_id'];before=sha(source);started=time.perf_counter()
    with closing(closed_source(source)) as original:
        record=database_record(original,sid)
        if record['status']!='completed' or record['state']['cycle']!=1000 or len(record['config']['agents'])!=100:
            raise ValueError('Database contradicts completed benchmark summary')
        # These late-history events are chosen before UI timing, so sampling does
        # not depend on which history region happens to be fastest at runtime.
        recent=[r[0] for r in original.execute('SELECT seq FROM v2_events WHERE session_id=? ORDER BY seq DESC LIMIT 64',(sid,))]
        replay_start=min(recent)
        paths.directory(target.parent)
        with closing(sqlite3.connect(target)) as copied:
            original.backup(copied)
            if copied.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise AssertionError('Copy integrity failed')
            if database_record(copied,sid)!=record:raise AssertionError('Backup content differs from benchmark')
    if sha(source)!=before:raise AssertionError('Original benchmark changed during read-only backup')
    return record,{'method':'sqlite3 backup from closed source opened mode=ro&immutable=1',
                   'source':str(source),'source_sha256_before':before,'copy':str(target),
                   'copy_bytes':target.stat().st_size,'backup_seconds':time.perf_counter()-started,
                   'original_unchanged_after_backup':True,'replay_start_seq':replay_start}


def selected_action(aid):
    return '[...document.querySelectorAll("#agent-list .agent-row")].find(e=>e.querySelector(".agent-id").textContent==='+json.dumps(aid)+').querySelector("button").click()'


def chart_condition(aid):
    # selectAgent mutates S.focus before its HTTP work. Require newly rendered
    # agent row, chart subtitle and actual SVG series, not that early state.
    encoded=json.dumps(aid)
    return ('(document.querySelector("#agent-list .agent-row.focus .agent-id")?.textContent==='+encoded+
           ' && document.querySelector("#chart-subtitle").textContent.startsWith('+encoded+'+" ·")'+
           ' && ["resource","bill","utility"].every(k=>{const p=[...document.querySelectorAll("#chart-"+k+" .chart-point")];return p.length>0 && p.every(e=>e.getAttribute("data-chart-agent")==='+encoded+')}))')


def distribution(values,failures):
    ordered=sorted(values);p95=ordered[math.ceil(len(values)*.95)-1] if values else None
    return {'requested_samples':30,'samples':len(values),'failed_samples':failures,'ms':values,'p95_ms':p95,
            'maximum_ms':max(values) if values else None,'threshold_ms':500,
            'passed':len(values)==30 and not failures and p95<=500}


def exercise(ui,sid,record,backup,evidence):
    ready(ui);ui.call('/resize',{'width':1366,'height':768});choose_session(ui,sid)
    live=ui.fetch('/api/v2/sessions/'+sid)
    assert live['state']==record['state'] and live['config']['config_hash']==record['config']['config_hash']
    assert live['state']['cycle']==1000 and len(live['config']['agents'])==100
    ui.fill('#agent-search','');ui.fill('#agent-sort','id','change');ui.checked('#only-shortage',False)
    visible=ui.evaluate('[...document.querySelectorAll("#agent-list .agent-id")].map(e=>e.textContent)')
    ids=[a['id'] for a in live['config']['agents']]
    selection_ids=[aid for aid in visible if aid in ids][:2]
    assert len(selection_ids)==2
    # Use existing full IDs from config that uniquely filter the real names/IDs.
    unique=[a['id'] for a in live['config']['agents'] if sum(a['id'].casefold() in (b['id']+' '+b['name']).casefold() for b in live['config']['agents'])==1]
    assert len(unique)>=2
    filter_ids=unique[-2:]
    initial=ui.state();assert initial['latest_cycle']==1000
    ui.capture('1000-cycle-fixed-history-before')
    groups={}
    for group in ('selection','filter','replay'):
        values=[];failures=[]
        if group=='selection':
            # Normalize to one selected series through normal checkbox events.
            chosen=ui.state()['selected']
            for aid in chosen[1:]:
                ui.fill('#agent-search',aid)
                ui.click('#agent-list .agent-row input[type=checkbox]')
                ui.wait('window.NegoWorkbench.getState().selected.length==='+str(len(chosen)-1))
                chosen=ui.state()['selected']
            ui.fill('#agent-search','')
        elif group=='filter':ui.click('#view-allocation')
        else:
            ui.fill('#agent-search','')
            ui.fill('#event-jump-seq',backup['replay_start_seq']);ui.click('.event-jump button[type=submit]')
            ui.wait('window.NegoWorkbench.getState().cursor==='+str(backup['replay_start_seq'])+' && document.querySelector("#allocation-results").textContent.includes("游标 #'+str(backup['replay_start_seq'])+'")',60)
        for index in range(30):
            if group=='selection':
                focused=ui.evaluate('document.querySelector("#agent-list .agent-row.focus .agent-id")?.textContent')
                aid=selection_ids[1] if focused==selection_ids[0] else selection_ids[0]
                action=selected_action(aid);condition=chart_condition(aid)
            elif group=='filter':
                aid=filter_ids[index%2]
                action='const e=document.querySelector("#agent-search");e.value='+json.dumps(aid)+';e.dispatchEvent(new Event("input",{bubbles:true}))'
                condition='document.querySelectorAll("#agent-list .agent-row").length===1 && document.querySelector("#agent-list .agent-id")?.textContent==='+json.dumps(aid)+' && document.querySelector("#allocation-results").textContent.includes("筛选 1 家，显示 1 家")'
            else:
                cursor=ui.state()['cursor'];action='document.querySelector("#replay-next").click()'
                condition='window.NegoWorkbench.getState().cursor>'+str(cursor)+' && document.querySelector("#event-detail").textContent.includes("事件 #"+window.NegoWorkbench.getState().cursor) && document.querySelector("#allocation-results").textContent.includes("游标 #"+window.NegoWorkbench.getState().cursor)'
            try:values.append(measure(ui,action,condition))
            except Exception as exc:
                failures.append({'sample':index+1,'error':str(exc)})
                break
        groups[group]=distribution(values,failures)
        ui.note('long_history_performance_group',group=group,samples=len(values),p95_ms=groups[group]['p95_ms'],passed=groups[group]['passed'])
        (evidence/'performance-progress.json').write_text(json.dumps(groups,ensure_ascii=False,indent=2),encoding='utf-8')
    final_state=ui.state()
    assert final_state['loaded_events']<=200 and final_state['loaded_chain']<=100
    assert all(count<=200 for count in final_state['loaded_points'].values())
    ui.capture('1000-cycle-late-replay-after')
    ui.click('#return-live');ui.wait('window.NegoWorkbench.getState().cursor===null')
    final=ui.fetch('/api/v2/sessions/'+sid)
    assert final['state']==record['state'] and final['last_seq']==record['last_seq']
    result={'session_id':sid,'firms':len(ids),'cycles':live['state']['cycle'],'events':record['events'],'samples_in_database':record['samples'],
            'selection_ids':selection_ids,'filter_ids':filter_ids,'replay_start_seq':backup['replay_start_seq'],
            'method':'normal DOM action to complete rendered agent/charts or event/allocation state, then two animation frames; performance.now; no excluded warmup',
            'hardware':{'platform':platform.platform(),'processor':platform.processor(),'logical_cpus':os.cpu_count()},
            'window':ui.evaluate('({width:innerWidth,height:innerHeight,dpr:devicePixelRatio})'),
            'groups':groups,'bounded_dom':final_state,'no_new_cycles_or_events':True,'passed':all(row['passed'] for row in groups.values())}
    (evidence/'long-history-performance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('exe','runtime-root','evidence-dir','benchmark-summary'):parser.add_argument('--'+key,required=True)
    args=parser.parse_args();args.replay=None
    paths=RuntimePaths.create(runtime=args.runtime_root)
    evidence=paths.checked(args.evidence_dir)
    if evidence.exists():raise FileExistsError('Use a new evidence directory')
    if paths.runtime.exists():raise FileExistsError('Use a new runtime-root')
    summary_path=paths.checked(args.benchmark_summary)
    summary=json.loads(summary_path.read_text(encoding='utf-8'))
    paths.activate();evidence=paths.directory(evidence)
    report={'status':'running','benchmark_summary':str(summary_path),'benchmark_summary_sha256':sha(summary_path),
            'tool_sha256':sha(Path(__file__)),'original_opened_by_app':False}
    backup=None
    try:
        record,backup=copy_database(paths,summary);report['backup']=backup
        report['fixture']={key:value for key,value in record.items() if key not in ('config','state')}
        launch=deepcopy(args);launch.evidence_dir=str(evidence/'desktop')
        desktop=run(launch,lambda ui:exercise(ui,summary['session_id'],record,backup,evidence))
        report['desktop']=desktop
        report['passed']=desktop['status']=='passed' and desktop['result']['passed']
        report['status']='passed' if report['passed'] else 'failed'
    except BaseException as exc:
        report.update(status='failed',passed=False,error=str(exc));raise
    finally:
        if backup:
            source=paths.checked(backup['source']);backup['source_sha256_after']=sha(source)
            backup['original_unchanged_after_ui']=backup['source_sha256_after']==backup['source_sha256_before']
            if not backup['original_unchanged_after_ui']:report.update(status='failed',passed=False,error='Original benchmark changed')
        (evidence/'long-history-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':report['passed'],'report':str(evidence/'long-history-report.json')},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
