"""G1.1 restart, offline, reconnect and bounded-history checks in the actual WebView.

DOM actions are developer automation, not native keyboard evidence.
"""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run
from ui_g11_acceptance import ready, cursor_case, save
from ui_extended_acceptance import choose


def reconnect(ui):
    sid = ui.create_preset(5, cycles=60, policy='rule_concession')
    ui.evaluate('window.__renderTimes=[];window.__renderObs=new MutationObserver(()=>{const s=window.NegoWorkbench.getState();if(s.latest_cycle>0&&!window.__renderTimes.some(r=>r.cycle===s.latest_cycle))window.__renderTimes.push({cycle:s.latest_cycle,visible_at:Date.now(),scanned_seq:s.scanned_seq})});window.__renderObs.observe(document.querySelector("#cycle-label"),{childList:true,subtree:true,characterData:true});return true;')
    ui.click('#run-start');ui.wait('window.NegoWorkbench.getState().latest_cycle>=5')
    before=ui.state()
    ui.evaluate('window.__realFetch=window.fetch.bind(window);window.__dropRequests=true;window.fetch=(...a)=>window.__dropRequests&&String(a[0]).includes("/api/v2")?Promise.reject(new TypeError("验收断线注入")):window.__realFetch(...a);return true;')
    ui.wait('document.querySelector("#connection-status").textContent.includes("连接中断")')
    ui.capture('disconnect-preserved-boundary')
    time.sleep(1.2)
    ui.evaluate('window.__dropRequests=false;return true;')
    ui.wait('document.querySelector("#connection-status").textContent.includes("已连接") && window.NegoWorkbench.getState().latest_cycle>'+str(before['latest_cycle']+2))
    after=ui.state()
    assert after['scanned_seq']>before['scanned_seq']
    duplicates=ui.evaluate('(()=>{const a=[...document.querySelectorAll("#event-list .event-seq")].map(e=>e.textContent);return a.length-new Set(a).size})()')
    assert duplicates==0
    ui.note('reconnect_incremental',before=before,after=after,duplicate_rows=duplicates)
    ui.wait('document.querySelector("#run-status").textContent==="已完成"',90)
    data=ui.export('json','reconnect-run');ui.export('csv','reconnect-metrics');ui.export('html','reconnect-offline')
    times=ui.evaluate('window.__renderTimes')
    committed={e['cycle']:datetime.fromisoformat(e['timestamp']).timestamp()*1000 for e in data['events'] if e['type']=='cycle_end'}
    measurements=[{'cycle':r['cycle'],'event_to_visible_ms':r['visible_at']-committed[r['cycle']]} for r in times if r['cycle'] in committed]
    vals=sorted(r['event_to_visible_ms'] for r in measurements)
    assert vals and min(vals)>=0
    seen={r['cycle'] for r in measurements}
    report={'session_id':sid,'method':'persisted_cycle_end_timestamp_to_DOM_MutationObserver',
        'timestamp_limit':'Event timestamp is written inside the transaction, before COMMIT; this measures an upper estimate of commit-to-DOM latency. Includes injected disconnection; model waiting is absent.',
        'samples':len(vals),'observation_window_cycles':60,'omitted_cycles':[i for i in range(1,61) if i not in seen],
        'p95_ms':vals[math.ceil(.95*len(vals))-1],'max_ms':max(vals),'measurements':measurements,'target_ms':500}
    report['target_met']=report['p95_ms']<500
    save(ui,'ui-visible-latency.json',report);ui.capture('reconnected-complete')
    return report


def history(ui,args):
    t=time.perf_counter();choose(ui,args.session_id)
    load_ms=(time.perf_counter()-t)*1000
    ui.fill('#agent-search','F100');ui.wait('document.querySelectorAll("#agent-list .agent-row").length===1')
    ui.click('#agent-list .agent-row button')
    ui.wait('window.NegoWorkbench.getState().selected.includes("F100") && window.NegoWorkbench.getState().loaded_points.F100===200')
    snap=ui.fetch('/api/v2/sessions/'+args.session_id)
    assert snap['state']['cycle']==1000
    ui.capture('1000-cycle-F100-three-charts')
    observations=[]
    for index in range(5):
        state=ui.state()
        assert state['loaded_events']<=200 and state.get('loaded_chain',0)<=100
        assert max(state['loaded_points'].values())<=200
        observations.append({'page':index,'state':state,'dom_nodes':ui.evaluate('document.querySelectorAll("*").length')})
        previous=ui.evaluate('document.querySelector("#series-window-label").textContent')
        ui.click('#series-earlier')
        ui.wait('document.querySelector("#series-window-label").textContent!=='+json.dumps(previous))
    ui.capture('bounded-earlier-history')
    ui.click('#return-live');ui.wait('window.NegoWorkbench.getState().cursor===null')
    ui.call('/resize',{'width':760,'height':900})
    ui.evaluate('document.querySelector("#charts").scrollIntoView({block:"start"});return true;')
    ui.capture('narrow-three-charts')
    layout=ui.evaluate('({width:innerWidth,scrollWidth:document.documentElement.scrollWidth,charts:[...document.querySelectorAll(".metric-chart svg")].length})')
    assert layout['charts']==3
    ui.call('/resize',{'width':1440,'height':960})
    t=time.perf_counter();ui.evaluate('location.reload();return true;')
    ready(ui);choose(ui,args.session_id)
    reload_ms=(time.perf_counter()-t)*1000
    ui.note('bounded_long_history',session_id=args.session_id,observations=observations,load_ms=load_ms,reload_ms=reload_ms,layout=layout)
    return {'session_id':args.session_id,'count':100,'cycles':1000,'load_ms':load_ms,'reload_ms':reload_ms,'observations':observations,'layout':layout,'physical_keyboard_verified':False}


def exercise(ui,args):
    ready(ui)
    if args.mode in ('restart','offline'):
        expected=json.loads(RuntimePaths.create().checked(args.expected).read_text(encoding='utf-8'))
        if args.mode=='restart':choose(ui,expected['session']['id'])
        else:ui.wait('document.querySelector("#connection-status").textContent.includes("离线回放")')
        result=cursor_case(ui,expected)
        if args.mode=='offline':
            assert ui.evaluate('document.querySelector("#run-start").disabled&&document.querySelector("#run-step").disabled')
        return result
    if args.mode=='history':return history(ui,args)
    return reconnect(ui)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('exe','runtime-root','evidence-dir'):p.add_argument('--'+name,required=True)
    p.add_argument('--replay');p.add_argument('--expected');p.add_argument('--session-id')
    p.add_argument('--mode',choices=('restart','offline','history','reconnect'),required=True)
    args=p.parse_args()
    print(json.dumps(run(args,lambda ui:exercise(ui,args)),ensure_ascii=False,indent=2))
