"""Actual Go WebView energy workbench, exports, replay and bounded UI latency.

Project acceptance-bridge DOM interactions are automated. Optional native keys
target only the verified foreground test window. CSS zoom is a layout simulation,
not a claim about native OS DPI.
All files and desktop profiles use RuntimePaths under the authorized workspace.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import platform
import sys

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run
from recompute_energy_export import verify as verify_energy_export


def save(ui,name,data):
    path=ui.evidence/name
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    return str(path)


def capture_stable(ui,name,selector=None):
    """Capture the intended panel after finite CSS transitions have finished."""
    if selector:
        ui.evaluate('document.querySelector('+json.dumps(selector)+').scrollIntoView({block:"start"});window.scrollBy(0,-document.querySelector(".app-header").getBoundingClientRect().height-12);return true;')
    ui.evaluate('return Promise.all(document.getAnimations().filter(a=>a.effect.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>null))).then(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)))));')
    return ui.capture(name)


def ready(ui):
    ui.wait('!!window.NegoWorkbench && document.readyState==="complete"')
    ui.wait('document.querySelector("#connection-status").textContent.includes("已连接") || document.querySelector("#connection-status").textContent.includes("离线回放")')
    ui.evaluate('window.__g12Errors=[];window.addEventListener("error",e=>window.__g12Errors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__g12Errors.push(String(e.reason)));return true;')


def close_scenario(ui):
    if ui.evaluate('document.querySelector("#scenario-dialog").open'):
        ui.click('#scenario-dialog .dialog-header button')


def return_live(ui):
    ui.click('#return-live')
    ui.wait('window.NegoWorkbench.getState().cursor===null && document.querySelector("#return-live").disabled')


def wait_event_rendered(ui,seq):
    # S.event/cursor change before async snapshot and series requests finish.
    ui.wait('window.NegoWorkbench.getState().event_seq==='+str(seq)+' && window.NegoWorkbench.getState().cursor==='+str(seq)+
            ' && [...document.querySelectorAll("#event-detail dl dd")].some(e=>e.textContent.endsWith("事件 #'+str(seq)+'"))'+
            ' && document.querySelector("#allocation-results").textContent.includes("游标 #'+str(seq)+'")')


def verified_evidence(ui):
    """Return the number of actual expansion clicks; same-event cache is valid."""
    selector='#event-detail .decision-evidence'
    ui.wait('!!document.querySelector('+json.dumps(selector)+')')
    text=ui.evaluate('document.querySelector('+json.dumps(selector)+').textContent')
    if '哈希核验一致' in text:return 0
    if ui.evaluate('!!document.querySelector('+json.dumps(selector+' button')+')'):
        ui.click(selector+' button')
        ui.wait('(()=>{const e=document.querySelector('+json.dumps(selector)+');return !!e && !e.querySelector("button")})()')
        text=ui.evaluate('document.querySelector('+json.dumps(selector)+').textContent')
        assert '哈希核验一致' in text,text
        return 1
    raise AssertionError('Decision evidence unavailable: '+text)


def choose_session(ui,sid):
    close_scenario(ui)
    ui.fill('#session-select',sid,'change')
    ui.wait('window.NegoWorkbench.getState().session_id==='+json.dumps(sid))
    ui.wait('document.querySelectorAll(".metric-chart svg").length===3')


def input_templates(ui):
    """Download product templates and import their exact bytes via file control."""
    rows=[]
    ui.evaluate('window.__g12Export=null;if(!window.__g12BlobURL){window.__g12BlobURL=URL.createObjectURL.bind(URL);URL.createObjectURL=(blob)=>{blob.text().then(text=>window.__g12Export={text,type:blob.type});return window.__g12BlobURL(blob)}};return true;')
    before=ui.evaluate('[...document.querySelectorAll("#config-agents tbody tr")].map(r=>({id:r.querySelector("[data-field=id]").value,initial:r.querySelector("[data-field=initial_energy]").value}))')
    for format in ('json','csv'):
        ui.evaluate('window.__g12Export=null;return true;');ui.click('#energy-template-'+format)
        ui.wait('window.__g12Export!==null')
        blob=ui.evaluate('window.__g12Export')
        content=blob['text']
        filename='electricity-ui-template.'+format
        (ui.evidence/filename).write_text(content,encoding='utf-8')
        ui.inject_file(filename,content)
        ui.wait('document.querySelector("#notice").textContent.includes('+json.dumps(filename)+')')
        after=ui.evaluate('[...document.querySelectorAll("#config-agents tbody tr")].map(r=>({id:r.querySelector("[data-field=id]").value,initial:r.querySelector("[data-field=initial_energy]").value}))')
        assert before==after,(format,before,after)
        assert ui.evaluate('document.querySelector("#config-resource-unit").value')=='kWh'
        ui.click('#config-validate');ui.wait('!document.querySelector("#config-create").disabled')
        rows.append({'format':format,'sha256':hashlib.sha256(content.encode('utf-8')).hexdigest(),'exact_values_preserved':True})
    ui.capture('energy-json-csv-template-precheck');ui.note('energy_templates_imported',formats=rows)
    save(ui,'energy-template-imports.json',rows)
    return rows


def create_energy(ui,count):
    if not ui.evaluate('document.querySelector("#scenario-dialog").open'):ui.click('#new-scenario')
    ui.fill('#preset-name','electricity','change');ui.fill('#preset-count',count,'change')
    ui.click('#preset-load')
    ui.wait('document.querySelectorAll("#config-agents tbody tr").length==='+str(count)+' && document.querySelector("#config-resource-unit").value==="kWh"')
    if count==2:input_templates(ui)
    ui.fill('#config-cycle-limit',12);ui.fill('#config-interval',0)
    ui.fill('#config-policy','rule_concession','change')
    if count==2:
        input_selector='#config-agents tbody tr:first-child [data-field="initial_energy"]'
        original=ui.evaluate('document.querySelector('+json.dumps(input_selector)+').value')
        ui.fill(input_selector,'0.15');ui.click('#config-validate')
        ui.wait('document.querySelector("#validation-result").textContent.includes("整数倍")')
        assert ui.evaluate('document.querySelector("#config-create").disabled')
        ui.capture('energy-invalid-quantum-precheck')
        ui.fill(input_selector,original)
        minimum='#config-agents tbody tr:first-child [data-field="hard_min_energy"]'
        old_minimum=ui.evaluate('document.querySelector('+json.dumps(minimum)+').value')
        ui.fill(minimum,'20.0');ui.click('#config-validate')
        ui.wait('document.querySelector("#validation-result .issue")!==null')
        assert ui.evaluate('document.querySelector("#config-create").disabled')
        ui.capture('energy-infeasible-minimum-precheck');ui.fill(minimum,old_minimum)
        ui.note('energy_precheck_rejected_without_session',checks=['off_grid_decimal','infeasible_hard_minimum'])
    previous=ui.state().get('session_id')
    ui.click('#config-validate');ui.click('#config-create')
    ui.wait('window.NegoWorkbench.getState().session_id && window.NegoWorkbench.getState().session_id!=='+json.dumps(previous))
    sid=ui.state()['session_id']
    before=ui.fetch('/api/v2/sessions/'+sid)
    assert before['status']=='created' and before['state']['cycle']==0
    assert before['config']['model_version']=='electricity_single_slot_v1'
    assert before['config']['provenance']['source_kind']=='synthetic'
    ui.click('#run-start');ui.wait('document.querySelector("#run-status").textContent==="已完成"',180)
    after=ui.fetch('/api/v2/sessions/'+sid)
    assert after['state']['cycle']==12 and after['state']['trade_count']>0
    assert 'kWh' in ui.evaluate('document.querySelector("#resource-overview").innerText')
    ui.note('energy_created_and_run',count=count,session_id=sid,cycles=12,trades=after['state']['trade_count'])
    return sid


def export(ui,format,label):
    ui.evaluate('window.__g12Export=null;if(!window.__g12BlobURL){window.__g12BlobURL=URL.createObjectURL.bind(URL);URL.createObjectURL=(blob)=>{blob.text().then(text=>window.__g12Export={text,type:blob.type});return window.__g12BlobURL(blob)}};return true;')
    ui.click('#export-'+format);ui.wait('window.__g12Export!==null',120)
    blob=ui.evaluate('window.__g12Export')
    path=ui.evidence/(label+'.'+format);path.write_text(blob['text'],encoding='utf-8')
    ui.note('energy_export',format=format,path=str(path),cursor=ui.state()['cursor'])
    return json.loads(blob['text']) if format=='json' else path


def recompute(data,csv_path=None):
    """Use the independent 100-digit verifier, including every sample/snapshot."""
    return verify_energy_export(data,Path(csv_path).read_text(encoding='utf-8-sig') if csv_path else None)


def show_trade(ui,data,count):
    if count>10:
        ui.click('#view-matrix');ui.wait('!!document.querySelector("#transfer-matrix .matrix-cell")')
        ui.click('#transfer-matrix .matrix-cell')
        ui.wait('window.NegoWorkbench.getState().cursor!==null && document.querySelector("#event-detail .trade-terms")!==null')
        seq=ui.state()['cursor'];trade=next(e for e in data['events'] if e['seq']==seq)
        major_operations=3
        entry='matrix tab, nonzero cell, original decision evidence'
    else:
        # Trade filtering searches the indexed history rather than just the
        # latest 200 generic events. Count that explicit filter change.
        selector='#event-list .event-row:has(.event-tag.trade)'
        extra=0
        if not ui.evaluate('!!document.querySelector('+json.dumps(selector)+')'):
            ui.fill('#event-kind','trade','change');extra+=1
        ui.wait('!!document.querySelector('+json.dumps(selector)+')')
        label=ui.evaluate('document.querySelector('+json.dumps(selector)+').querySelector(".event-seq").textContent')
        seq=int(label.rsplit('#',1)[1]);trade=next(e for e in data['events'] if e['seq']==seq)
        ui.click(selector)
        major_operations=2+extra
        entry=('select trade history filter, ' if extra else '')+'trade row, original decision evidence'
    wait_event_rendered(ui,seq)
    detail=ui.evaluate('document.querySelector("#event-detail").innerText')
    assert 'kWh' in detail and '交易前' in detail and '交易后' in detail and '总补偿' in detail
    for aid in (trade['payload']['buyer_id'],trade['payload']['seller_id']):
        assert aid in detail
        for stage in ('before','after'):
            assert trade['payload'][stage][aid]['energy_kwh'] in detail
    expansion_clicks=verified_evidence(ui)
    major_operations-=1-expansion_clicks
    boundary=ui.state()['cursor']
    seqs=ui.evaluate('([...document.querySelectorAll("#negotiation-chain [data-event-seq]")].map(e=>Number(e.dataset.eventSeq)))')
    assert all(s<=boundary for s in seqs)
    assert ui.state()['loaded_events']<=200 and ui.state()['loaded_chain']<=100
    historical=export(ui,'json',f'energy-{count}-trade-cursor')
    assert historical['read_range']['to_seq']==seq and max(e['seq'] for e in historical['events'])<=seq
    recompute(historical)
    capture_stable(ui,f'energy-{count}-trade-evidence','#event-detail')
    capture_stable(ui,f'energy-{count}-original-decision','#event-detail .decision-evidence')
    ui.note('trade_details_and_original_evidence',count=count,event_seq=seq,major_operations=major_operations,
            same_cursor=True,candidate_hash_verified=True)
    return_live(ui)
    return {'event_seq':seq,'major_operations':major_operations,'evidence_verified':True,'entry':entry,
            'scope':'one sampled committed trade; arbitrary historical trade navigation not established'}


def arrow_geometry(ui,label):
    result=ui.evaluate('''(()=>{const graph=document.querySelector('#relationship-graph');
      const boxes=[...graph.querySelectorAll('[data-agent-id] rect')].map(e=>({x:+e.getAttribute('x'),y:+e.getAttribute('y'),w:+e.getAttribute('width'),h:+e.getAttribute('height')}));
      const arrows=[...graph.querySelectorAll('path[marker-end]')].map(e=>{const p=e.getPointAtLength(e.getTotalLength());return {x:p.x,y:p.y,marker:e.getAttribute('marker-end'),covered:boxes.some(b=>p.x>=b.x&&p.x<=b.x+b.w&&p.y>=b.y&&p.y<=b.y+b.h)}});
      const nodeOverlaps=[];for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){const a=boxes[i],b=boxes[j];if(a.x<b.x+b.w&&a.x+a.w>b.x&&a.y<b.y+b.h&&a.y+a.h>b.y)nodeOverlaps.push([i,j]);}
      return {nodes:boxes.length,nodeOverlaps,arrows,context:document.querySelector('#graph-context').textContent};})()''')
    assert result['arrows'] and all(not a['covered'] and math.isfinite(a['x']) and math.isfinite(a['y']) for a in result['arrows']),result
    ui.note('arrow_boundary_check',label=label,arrows=len(result['arrows']))
    return result


def direct_trade_navigation(ui,data,count):
    """Use product sequence input; the event filter deliberately hides trades."""
    trades=[event for event in data['events'] if event['type']=='trade']
    sampled=list({event['seq']:event for event in (trades[0],trades[len(trades)//2],trades[-1])}.values())
    results=[]
    ui.fill('#event-kind','progress','change')
    for trade in sampled:
        if ui.state()['cursor'] is not None:
            return_live(ui)
        ui.fill('#event-jump-seq',trade['seq'])
        ui.click('.event-jump button[type=submit]')
        wait_event_rendered(ui,trade['seq'])
        detail=ui.evaluate('document.querySelector("#event-detail").textContent')
        assert 'kWh' in detail and '交易前' in detail and '交易后' in detail
        expansion_clicks=verified_evidence(ui)
        assert ui.state()['cursor']==trade['seq']
        results.append({'event_seq':trade['seq'],'operations':['enter known event number','submit locate']+(['expand original evidence'] if expansion_clicks else []),
                        'major_operations':2+expansion_clicks,'evidence_already_verified':not bool(expansion_clicks),'filtered_trade_reached':True})
    ui.capture(f'energy-{count}-direct-historical-trade')
    return_live(ui)
    ui.fill('#event-kind','business','change')
    return {'total_trades':len(trades),'samples':results,'scope':'first/middle/last committed trade via same unrestricted sequence locator; known event number is precondition'}


def relations(ui,count):
    ui.click('#view-relations')
    original=arrow_geometry(ui,'original')
    if count<=8:assert not original['nodeOverlaps'],original
    if count==2:
        # Synthetic keyboard events exercise the same node relocation handler;
        # this is expressly not native physical-keyboard acceptance.
        for label,left,down in [('vertical',38,10),('diagonal',-18,-5)]:
            ui.evaluate('const key='+json.dumps('ArrowLeft' if left>0 else 'ArrowRight')+';for(let i=0;i<'+str(abs(left))+';i++)document.querySelectorAll("#relationship-graph [data-agent-id]")[1].dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true}));return true;')
            ui.evaluate('const key='+json.dumps('ArrowDown' if down>0 else 'ArrowUp')+';for(let i=0;i<'+str(abs(down))+';i++)document.querySelectorAll("#relationship-graph [data-agent-id]")[1].dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true}));return true;')
            arrow_geometry(ui,label)
        ui.click('#graph-zoom-in');arrow_geometry(ui,'zoomed');ui.click('#graph-reset')
    if count==100:assert original['nodes']<=12,original
    capture_stable(ui,f'energy-{count}-relations','.graph-panel')
    ui.click('#view-allocation')
    assert '预计净账单' in ui.evaluate('document.querySelector("#allocation-results").textContent')
    capture_stable(ui,f'energy-{count}-allocation','#allocation-panel')


def measure(ui,action,condition):
    script='''return new Promise((resolve,reject)=>{const start=performance.now();let done=false;
      const end=()=>{if(done)return;done=true;observer.disconnect();clearTimeout(timer);requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(performance.now()-start)));};
      const check=()=>{if(CONDITION)end();};const observer=new MutationObserver(check);
      observer.observe(document.body,{childList:true,subtree:true,attributes:true,characterData:true});
      const timer=setTimeout(()=>{observer.disconnect();reject(Error('UI performance action timed out'))},10000);
      ACTION;check();});'''.replace('CONDITION',condition).replace('ACTION',action)
    return float(ui.evaluate(script))


def performance(ui,sid):
    results={}
    ui.fill('#agent-search','');ui.fill('#agent-sort','id','change')
    for group in ('selection','filter','replay'):
        values=[];failures=[]
        if group=='filter':ui.click('#view-allocation')
        if group=='replay':
            ui.fill('#agent-search','');ui.click('#replay-first')
            ui.wait('window.NegoWorkbench.getState().cursor===window.NegoWorkbench.getState().initial_seq')
        for index in range(30):
            if group=='selection':
                focused=ui.evaluate('document.querySelector("#agent-list .agent-row.focus .agent-id")?.textContent')
                aid='F002' if focused=='F001' else 'F001'
                action='[...document.querySelectorAll("#agent-list .agent-row")].find(e=>e.querySelector(".agent-id").textContent==='+json.dumps(aid)+').querySelector("button").click()'
                condition='document.querySelector("#agent-list .agent-row.focus .agent-id")?.textContent==='+json.dumps(aid)
            elif group=='filter':
                aid=('F099','F100')[index%2]
                action='const e=document.querySelector("#agent-search");e.value='+json.dumps(aid)+';e.dispatchEvent(new Event("input",{bubbles:true}))'
                condition='document.querySelectorAll("#agent-list .agent-row").length===1 && document.querySelector("#agent-list .agent-id")?.textContent==='+json.dumps(aid)
            else:
                cursor=ui.state()['cursor']
                action='document.querySelector("#replay-next").click()'
                # S.cursor is assigned before fetch completes: require the new
                # detail and resource result to be rendered at that same cursor.
                condition='window.NegoWorkbench.getState().cursor>'+str(cursor)+' && document.querySelector("#event-detail").textContent.includes("事件 #"+window.NegoWorkbench.getState().cursor) && document.querySelector("#allocation-results").textContent.includes("游标 #"+window.NegoWorkbench.getState().cursor)'
            try:values.append(measure(ui,action,condition))
            except Exception as exc:
                failures.append({'sample':index+1,'error':str(exc)})
                break
        ordered=sorted(values);p95=ordered[math.ceil(len(values)*.95)-1] if values else None
        results[group]={'requested_samples':30,'samples':len(values),'failed_samples':failures,'ms':values,'p95_ms':p95,'maximum_ms':max(values) if values else None,'threshold_ms':500,'passed':len(values)==30 and not failures and p95<=500}
    return_live(ui)
    result={'session_id':sid,'firms':100,'cycles':12,'method':'DOM action to observed rendered state plus two animation frames; performance.now',
            'hardware':{'platform':platform.platform(),'processor':platform.processor()},'window':ui.evaluate('({width:innerWidth,height:innerHeight,dpr:devicePixelRatio})'),
            'completion_condition':'rendered DOM at the new selection/cursor, not early JavaScript state assignment',
            'groups':results,'passed':all(g['passed'] for g in results.values())}
    save(ui,'energy-ui-performance.json',result)
    return result


def layouts(ui):
    rows=[]
    for width,height,zoom in ((1366,768,1),(1920,1080,1),(1366,768,1.25),(1920,1080,1.5),(760,900,1)):
        ui.call('/resize',{'width':width,'height':height})
        ui.evaluate('document.documentElement.style.zoom='+json.dumps(str(zoom))+';window.scrollTo(0,0);return true;')
        row=ui.evaluate('({innerWidth,innerHeight,clientWidth:document.documentElement.clientWidth,scrollWidth:document.documentElement.scrollWidth,dpr:devicePixelRatio,buttons:[...document.querySelectorAll(".workspace-tabs button")].filter(e=>!e.hidden).map(e=>({id:e.id,width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height,font:getComputedStyle(e).fontSize}))})')
        row.update(requested_width=width,requested_height=height,css_zoom=zoom,native_system_dpi_tested=False)
        row['passed']=row['scrollWidth']<=row['clientWidth']+2 and all(b['width']>0 and b['height']>=20 for b in row['buttons'])
        rows.append(row);capture_stable(ui,f'layout-{width}x{height}-css{int(zoom*100)}')
    ui.evaluate('document.documentElement.style.zoom="1";return true;');ui.call('/resize',{'width':1366,'height':768})
    save(ui,'energy-layouts.json',rows)
    return rows


def native_keyboard(ui):
    """Trusted native input, with target PID ownership checked for every key."""
    from ui_extended_acceptance import own_keyboard
    focused=ui.call('/focus',{})
    ui.desktop_pid=focused['desktop_pid']
    ui.evaluate('window.__nativeEnergyKeys=[];document.addEventListener("keydown",e=>window.__nativeEnergyKeys.push({key:e.key,isTrusted:e.isTrusted,target:e.target.id||e.target.getAttribute("aria-label")}),true);document.querySelector("#view-negotiation").focus();return true;')
    own_keyboard(ui,0x09)
    ui.wait('document.activeElement?.id==="view-relations"')
    own_keyboard(ui,0x0D)
    ui.wait('document.querySelector("#view-relations").getAttribute("aria-pressed")==="true"')
    original=ui.evaluate('const node=document.querySelector("#relationship-graph [data-agent-id]");node.focus();return {id:node.dataset.agentId,x:+node.querySelector("rect").getAttribute("x")};')
    own_keyboard(ui,0x27)
    rect_selector='#relationship-graph [data-agent-id="'+original['id']+'"] rect'
    ui.wait('+document.querySelector('+json.dumps(rect_selector)+').getAttribute("x")==='+str(original['x']+10))
    ui.fill('#granularity','event','change')
    ui.wait('!!document.querySelector("#chart-resource .chart-point")')
    ui.evaluate('document.querySelector("#chart-resource .chart-point").scrollIntoView({block:"center"});document.querySelector("#chart-resource .chart-point").focus();return true;')
    previous_label=ui.evaluate('document.activeElement.getAttribute("aria-label")')
    own_keyboard(ui,0x27)
    ui.wait('document.activeElement?.classList.contains("chart-point") && document.activeElement.getAttribute("aria-label")!=='+json.dumps(previous_label))
    label=ui.evaluate('document.activeElement.getAttribute("aria-label")')
    import re
    sequence=int(re.search(r'事件(\d+)',label).group(1))
    own_keyboard(ui,0x0D)
    wait_event_rendered(ui,sequence)
    keys=ui.evaluate('window.__nativeEnergyKeys')
    assert all(any(row['key']==key and row['isTrusted'] for row in keys) for key in ('Tab','Enter','ArrowRight'))
    focusable=ui.evaluate('({chart_points:document.querySelectorAll(".chart-point").length,chart_tab_stops:[...document.querySelectorAll(".chart-point")].filter(e=>e.getAttribute("tabindex")==="0").length,selected:window.NegoWorkbench.getState().selected.length})')
    assert focusable['chart_tab_stops']<=3*focusable['selected'],focusable
    ui.capture('energy-native-tab-enter-arrows');return_live(ui)
    report={'verified':True,'method':'Win32 keybd_event after verified own foreground; browser isTrusted recorded','keys':keys,'chart_focus_bounds':focusable}
    save(ui,'energy-native-keyboard.json',report)
    return report


def first_launch(ui):
    ready(ui);result={'sessions':{},'physical_keyboard_verified':False,'native_dpi_verified':False}
    ui.call('/resize',{'width':1366,'height':768})
    for count in (2,8,100):
        sid=create_energy(ui,count)
        data=export(ui,'json',f'energy-{count}-final')
        csv_path=export(ui,'csv',f'energy-{count}-metrics')
        html=export(ui,'html',f'energy-{count}-offline')
        verification=recompute(data,csv_path)
        verification.update(export_sha256=hashlib.sha256((ui.evidence/f'energy-{count}-final.json').read_bytes()).hexdigest(),
                            csv_sha256=hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                            verifier_sha256=hashlib.sha256((ROOT/'tools/recompute_energy_export.py').read_bytes()).hexdigest())
        save(ui,f'energy-{count}-independent-recompute.json',verification)
        detail=show_trade(ui,data,count);direct=direct_trade_navigation(ui,data,count);relations(ui,count)
        result['sessions'][str(count)]={'id':sid,'last_seq':data['session']['last_seq'],'state':data['session']['state'],
                                      'config_hash':data['session']['config']['config_hash'],'html':str(html),'json':str(ui.evidence/f'energy-{count}-final.json'),
                                      'independent':verification,'detail':detail,'direct_navigation':direct}
        if count==100:
            ui.click('#view-matrix');ui.wait('!!document.querySelector("#transfer-matrix .matrix-cell")')
            ui.fill('#agent-search','F100')
            ui.wait('document.querySelectorAll("#agent-list .agent-row").length===1')
            assert 'F100' in ui.evaluate('document.querySelector("#agent-list").textContent')
            matrix=ui.evaluate('({text:document.querySelector("#transfer-matrix").textContent,cells:[...document.querySelectorAll("#transfer-matrix .matrix-cell")].map(e=>e.textContent)})')
            assert all('F100' in text for text in matrix['cells'])
            ui.capture('energy-100-matrix-filter-F100');save(ui,'energy-100-matrix.json',matrix)
            ui.fill('#agent-search','');result['performance']=performance(ui,sid)
            result['layouts']=layouts(ui)
            if getattr(ui,'native_keyboard_enabled',False):
                result['native_keyboard']=native_keyboard(ui);result['physical_keyboard_verified']=True
    result['javascript_errors']=ui.evaluate('window.__g12Errors')
    result['navigation_sample_passed']=all(s['detail']['major_operations']<=3 for s in result['sessions'].values())
    result['unverified']=([] if result['physical_keyboard_verified'] else ['physical_Tab_Enter'])+['native_OS_125_150_percent_DPI','human_screenshot_review',
                          'all_historical_trades_exhaustive_navigation; first/middle/last sampled instead']
    result['passed']=not result['javascript_errors'] and result['performance']['passed'] and all(r['passed'] for r in result['layouts']) and result['navigation_sample_passed']
    save(ui,'energy-first-result.json',result)
    return result


def restart_launch(ui,first):
    ready(ui);checks=[]
    for count,saved in first['sessions'].items():
        choose_session(ui,saved['id'])
        snap=ui.fetch('/api/v2/sessions/'+saved['id'])
        assert snap['state']==saved['state'] and snap['last_seq']==saved['last_seq']
        assert snap['config']['config_hash']==saved['config_hash']
        assert 'kWh' in ui.evaluate('document.querySelector("#resource-overview").textContent')
        checks.append({'firms':int(count),'session_id':saved['id'],'state_and_configuration_unchanged':True})
    ui.capture('energy-restart-100-preserved')
    return {'passed':True,'checks':checks,'javascript_errors':ui.evaluate('window.__g12Errors')}


def offline_launch(ui,saved):
    ready(ui)
    ui.wait('document.querySelector("#connection-status").textContent.includes("离线回放")')
    assert ui.evaluate('document.querySelector("#run-start").disabled && document.querySelector("#run-step").disabled')
    assert ui.state()['session_id']==saved['id']
    assert 'kWh' in ui.evaluate('document.querySelector("#resource-overview").textContent')
    ui.click('#replay-first');ui.wait('window.NegoWorkbench.getState().cursor===window.NegoWorkbench.getState().initial_seq')
    ui.click('#view-allocation');ui.capture('energy-offline-initial-allocation')
    return {'passed':True,'read_only':True,'model_version':'electricity_single_slot_v1','initial_cursor':ui.state()['cursor']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True);parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--native-keyboard',action='store_true',help='Send native keys only to verified own foreground test window')
    args=parser.parse_args();args.replay=None
    paths=RuntimePaths.create(runtime=args.runtime_root).activate();root=paths.directory(args.evidence_dir)
    if any((root/name).exists() for name in ('first','restart','offline')):raise FileExistsError('Use a new evidence directory')
    report={}
    try:
        launch=deepcopy(args);launch.evidence_dir=str(root/'first')
        def exercise(ui):
            ui.native_keyboard_enabled=args.native_keyboard
            return first_launch(ui)
        report['first']=run(launch,exercise)
        restart=deepcopy(args);restart.evidence_dir=str(root/'restart');report['restart']=run(restart,lambda ui:restart_launch(ui,report['first']['result']))
        saved=report['first']['result']['sessions']['2']
        offline=deepcopy(args);offline.evidence_dir=str(root/'offline');offline.replay=saved['html']
        report['offline']=run(offline,lambda ui:offline_launch(ui,saved))
        report['passed']=all(report[name]['status']=='passed' and report[name]['result']['passed'] for name in ('first','restart','offline'))
    except BaseException:
        report['passed']=False
        raise
    finally:(root/'energy-desktop-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'evidence':str(root),'passed':report['passed']},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
