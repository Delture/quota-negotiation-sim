"""Desktop restart/offline/long-history/keyboard/reconnect acceptance with saved evidence."""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime,timezone
import json
import math
from pathlib import Path
import sys
import time
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from ui_native_acceptance import run


def choose(ui,sid):
    ui.wait('!!window.NegoWorkbench')
    ui.fill('#session-select',sid,'change')
    ui.wait('window.NegoWorkbench.getState().session_id==='+json.dumps(sid)+' && !!document.querySelector("#chart-resource svg")')


def own_keyboard(ui,key):
    # Only target the current acceptance app window and verify foreground ownership.
    user=ctypes.WinDLL('user32',use_last_error=True)
    kernel=ctypes.WinDLL('kernel32')
    target=ui.desktop_pid
    user.GetForegroundWindow.restype=wintypes.HWND
    user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user.SetForegroundWindow.argtypes=[wintypes.HWND]
    user.IsWindowVisible.argtypes=[wintypes.HWND]
    found=[]
    cb=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    @cb
    def visit(hwnd,_):
        pid=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value==target and user.IsWindowVisible(hwnd):found.append(hwnd)
        return True
    user.EnumWindows(visit,0)
    if not found:raise RuntimeError('own window missing')
    user.SetForegroundWindow(found[0])
    hwnd=user.GetForegroundWindow();pid=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
    if pid.value!=target:raise RuntimeError('cannot establish own foreground; no key sent')
    user.keybd_event(key,0,0,0);user.keybd_event(key,0,2,0)
    ui.note('native_keyboard',virtual_key=key,target_pid=target)


def replay_check(ui,expected,offline=False):
    sid=expected['session']['id']
    if offline:
        ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("离线回放")')
    else:choose(ui,sid)
    trade=next(e for e in expected['events'] if e['type']=='trade' and e['payload']['buyer_id']=='C' and e['payload']['seller_id']=='D' and e['payload']['qty']==2)
    ui.select_event(trade)
    ui.wait('document.querySelector("#granularity").value==="event"')
    text=ui.evaluate('document.querySelector("#event-detail").innerText')
    for value in ('115.00','125.00','73.00','79.00','46.00','22.00'):
        assert value in text,(value,text)
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;')
    ui.capture('offline-same-trade' if offline else 'restarted-same-trade')
    bounds=ui.evaluate('Object.fromEntries(["resource","bill","utility"].map(k=>{const r=document.querySelector("#chart-"+k).getBoundingClientRect();return[k,{top:r.top,bottom:r.bottom,height:r.height}]}))')
    ui.note('same_trade_verified',session_id=sid,event_seq=trade['seq'],offline=offline,exact_values=list(trade['payload']['after'].values()),chart_bounds=bounds)
    if offline:
        assert ui.evaluate('document.querySelector("#run-start").disabled&&document.querySelector("#run-step").disabled')
        ui.click('#return-live')
        ui.click('#calls-open')
        ui.fill('#calls-owner','C','change')
        ui.wait('document.querySelector("#calls-summary").textContent.includes("0 次")')
        assert '费用未知' not in ui.evaluate('document.querySelector("#calls-summary").textContent')
        ui.capture('offline-agent-zero-calls')
        ui.click('#calls-dialog .dialog-header button')
        ui.note('offline_no_model_or_mutation',run_controls_disabled=True)
    return {'session_id':sid,'event_seq':trade['seq'],'offline':offline,'chart_bounds':bounds}


def history_check(ui):
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("已连接")')
    sid='099893d829094c33b7412a80aecb3b4d'
    choose(ui,sid)
    ui.fill('#agent-search','F100')
    ui.wait('document.querySelectorAll("#agent-list .agent-row").length===1')
    ui.click('#agent-list .agent-row button')
    ui.wait('window.NegoWorkbench.getState().selected.includes("F100") && window.NegoWorkbench.getState().loaded_points.F100===200')
    snap=ui.evaluate('return fetch('+json.dumps('/api/v2/sessions/'+sid)+',{credentials:"same-origin"}).then(r=>r.json()).then(s=>({state:{cycle:s.state.cycle},metrics:{agents:{F100:s.metrics.agents.F100}}}))')
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;')
    ui.capture('100-agents-F100-three-charts')
    state=ui.state();assert state['loaded_events']<=200 and max(state['loaded_points'].values())<=200
    assert snap['state']['cycle']==1000
    ui.click('#series-earlier')
    ui.wait('!document.querySelector("#series-window-label").textContent.includes("最新窗口")')
    ui.capture('1000-cycle-earlier-window')
    ui.note('bounded_long_history',session_id=sid,ui=ui.state(),agent_values=snap['metrics']['agents']['F100'])
    # Multiple visible series through normal checkboxes; never overlay 100 lines.
    for index,aid in enumerate(('F001','F002','F003'),2):
        ui.fill('#agent-search',aid)
        ui.wait('document.querySelectorAll("#agent-list .agent-row").length===1')
        ui.click('#agent-list .agent-row input[type=checkbox]')
        ui.wait(f'window.NegoWorkbench.getState().selected.length==={index}')
    ui.fill('#agent-search','')
    ui.wait('window.NegoWorkbench.getState().selected.length===4')
    ui.capture('four-agent-comparison')
    # Narrow actual native window, then access chart and detail via keyboard.
    ui.call('/resize',{'width':760,'height':900})
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});document.querySelector("#granularity").focus();return true;')
    if not getattr(ui,'skip_keyboard',False):
        ui.call('/focus',{})
        own_keyboard(ui,0x28);own_keyboard(ui,0x0D)
        ui.wait('document.querySelector("#granularity").value==="event"')
        ui.evaluate('window.__keyboardEvidence=[];document.addEventListener("keydown",e=>window.__keyboardEvidence.push({key:e.key,isTrusted:e.isTrusted,target:e.target.getAttribute("aria-label")}),true);document.querySelector("#chart-resource .chart-point").focus();return true;')
        own_keyboard(ui,0x09)
        ui.wait('document.activeElement?.classList.contains("chart-point")')
        selected=ui.evaluate('document.activeElement.getAttribute("aria-label")')
        import re
        selected_seq=int(re.search(r'事件(\d+)',selected).group(1))
        own_keyboard(ui,0x0D)
        ui.wait(f'window.NegoWorkbench.getState().event_seq==={selected_seq} && document.querySelector("#event-detail").textContent.includes("#{selected_seq}")')
        keys=ui.evaluate('window.__keyboardEvidence')
        assert any(k['key']=='Tab' and k['isTrusted'] for k in keys)
        assert any(k['key']=='Enter' and k['isTrusted'] for k in keys)
        ui.note('native_tab_enter_chart_detail',event_seq=selected_seq,keys=keys)
        for kind in ('bill','utility'):
            ui.evaluate(f'window.__keyboardEvidence=[];document.querySelector("#chart-{kind} .chart-point").scrollIntoView({{block:"center"}});document.querySelector("#chart-{kind} .chart-point").focus();return true;')
            own_keyboard(ui,0x09)
            ui.wait(f'document.activeElement?.closest("#chart-{kind}")!==null && document.activeElement.classList.contains("chart-point")')
            label=ui.evaluate('document.activeElement.getAttribute("aria-label")')
            sequence=int(re.search(r'事件(\d+)',label).group(1))
            own_keyboard(ui,0x0D)
            ui.wait(f'window.NegoWorkbench.getState().event_seq==={sequence} && document.querySelector("#event-detail").textContent.includes("#{sequence}")')
            observed=ui.evaluate('window.__keyboardEvidence')
            assert all(any(k['key']==key and k['isTrusted'] for k in observed) for key in ('Tab','Enter'))
            ui.note('native_tab_enter_chart_detail',chart=kind,event_seq=sequence,keys=observed)
        ui.evaluate('document.querySelector("#event-detail").scrollIntoView({block:"center"});return true;')
        ui.capture('native-keyboard-opened-event-details')
        ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;')
    ui.capture('narrow-trends')
    ui.note('narrow_access',ui=ui.state(),physical_keyboard_verified=not getattr(ui,'skip_keyboard',False),charts=ui.evaluate('["resource","bill","utility"].map(k=>({kind:k,exists:!!document.querySelector("#chart-"+k+" svg")}))'))
    ui.call('/resize',{'width':1440,'height':960})
    return {'session_id':sid,'count':100,'cycles':1000,'bounded_ui':state,'native_keyboard':not getattr(ui,'skip_keyboard',False),
            'unverified': ['physical_keyboard_screen_saver_input_desktop'] if getattr(ui,'skip_keyboard',False) else []}


def reconnect_check(ui):
    ui.wait('!!window.NegoWorkbench')
    sid=ui.create_preset(5,cycles=45)
    # Record actual render boundaries in browser time. Timestamp origin and sample
    # omissions are reported, rather than claiming storage p95 is UI latency.
    ui.evaluate('window.__renderTimes=[];window.__renderObs=new MutationObserver(()=>{const s=window.NegoWorkbench.getState();if(s.latest_cycle>0&&!window.__renderTimes.some(r=>r.cycle===s.latest_cycle))window.__renderTimes.push({cycle:s.latest_cycle,visible_at:Date.now(),scanned_seq:s.scanned_seq})});window.__renderObs.observe(document.querySelector("#cycle-label"),{childList:true,subtree:true,characterData:true});return true;')
    ui.click('#run-start');ui.wait('window.NegoWorkbench.getState().latest_cycle>=5')
    before=ui.state()
    ui.evaluate('window.__realFetch=window.fetch.bind(window);window.__dropRequests=true;window.fetch=(...a)=>window.__dropRequests&&String(a[0]).includes("/api/v2")?Promise.reject(new TypeError("验收断线注入")):window.__realFetch(...a);return true;')
    ui.wait('document.querySelector("#connection-status").textContent.includes("连接中断")')
    ui.capture('disconnected-preserved-boundary')
    time.sleep(1.2)
    ui.evaluate('window.__dropRequests=false;return true;')
    ui.wait('document.querySelector("#connection-status").textContent.includes("已连接") && window.NegoWorkbench.getState().latest_cycle>'+str(before['latest_cycle']+2))
    after=ui.state();assert after['scanned_seq']>before['scanned_seq']
    ui.note('reconnect_incremental',before=before,after=after,duplicate_rows=ui.evaluate('(()=>{const a=[...document.querySelectorAll("#event-list .event-seq")].map(e=>e.textContent);return a.length-new Set(a).size})()'))
    ui.wait('document.querySelector("#run-status").textContent==="已完成"',30)
    data=ui.export('json','reconnect-run')
    times=ui.evaluate('window.__renderTimes')
    committed={e['cycle']:datetime.fromisoformat(e['timestamp']).timestamp()*1000 for e in data['events'] if e['type']=='cycle_end'}
    measurements=[{'cycle':r['cycle'],'event_to_visible_ms':r['visible_at']-committed[r['cycle']]} for r in times if r['cycle'] in committed]
    vals=sorted(r['event_to_visible_ms'] for r in measurements)
    report={'session_id':sid,'method':'persisted_cycle_end_timestamp_to_DOM_MutationObserver','notes':'事件时间戳在事务内写入，可能略早于实际COMMIT；包含人工断线，未显示的周期不伪造样本。',
            'samples':len(vals),'total_cycles':45,'omitted_cycles':45-len(vals),'p95_ms':vals[math.ceil(.95*len(vals))-1], 'max_ms':max(vals),'measurements':measurements}
    (ui.evidence/'ui-visible-latency.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    ui.capture('reconnected-completed')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exe',required=True);p.add_argument('--runtime-root',required=True);p.add_argument('--evidence-dir',required=True)
    p.add_argument('--replay');p.add_argument('--expected');p.add_argument('--mode',choices=['restart','offline','history','reconnect'],required=True)
    p.add_argument('--skip-keyboard',action='store_true',help='Run independent history/layout checks, explicitly leave keyboard unverified')
    args=p.parse_args()
    expected=json.loads(Path(args.expected).read_text(encoding='utf-8')) if args.expected else None
    fn=(lambda ui:replay_check(ui,expected,args.mode=='offline')) if args.mode in ('restart','offline') else history_check if args.mode=='history' else reconnect_check
    original=fn
    def execute(ui):
        # Native bridge status is authenticated; pid never selected by a guessed title.
        ui.desktop_pid=json.loads((ui.evidence/'access.json').read_text(encoding='utf-8')).get('desktop_pid')
        ui.skip_keyboard=args.skip_keyboard
        return original(ui)
    print(json.dumps(run(args,exercise_fn=execute),ensure_ascii=False,indent=2))
