"""Verify curve -> individual trade -> relation and keyboard control in the real desktop."""
import argparse
import json
from pathlib import Path
from ui_native_acceptance import run
from ui_extended_acceptance import choose,own_keyboard


def exercise(ui):
    expected=json.loads(Path(ui.expected).read_text(encoding='utf-8'))
    sid=expected['session']['id'];choose(ui,sid)
    ui.fill('#agent-search','C');ui.click('#agent-list .agent-row button')
    ui.wait('window.NegoWorkbench.getState().selected.includes("C")')
    ui.fill('#granularity','cycle','change')
    selector='[...document.querySelectorAll("#chart-resource .chart-point")].find(e=>e.getAttribute("aria-label").includes("C 周期2 "))'
    ui.wait('!!'+selector)
    ui.evaluate('const e='+selector+';e.scrollIntoView({block:"center"});e.dispatchEvent(new MouseEvent("click",{bubbles:true}));return true;')
    ui.wait('document.querySelector("#event-detail").textContent.includes("查看本笔前后值")')
    ui.note('cycle_point_exposes_actual_trade',cycle=2,ui=ui.state())
    ui.click('#event-detail button.full')
    ui.wait('document.querySelector("#event-detail").textContent.includes("125.00")')
    ui.capture('cycle-point-to-trade-details')
    event_seq=ui.state()['event_seq']
    assert expected['events'][event_seq-1]['type']=='trade'
    ui.click('#return-live')
    # Keyboard activate a real graph node; trusted events confirm native routing.
    ui.call('/focus',{})
    ui.desktop_pid=json.loads((ui.evidence/'access.json').read_text(encoding='utf-8'))['desktop_pid']
    ui.evaluate('window.__trustedKeys=[];document.addEventListener("keydown",e=>window.__trustedKeys.push({key:e.key,isTrusted:e.isTrusted}),true);const n=[...document.querySelectorAll("#relationship-graph g[role=button]")].find(e=>e.getAttribute("aria-label").startsWith("D "));n.scrollIntoView({block:"center"});n.focus();return true;')
    own_keyboard(ui,0x0D)
    ui.wait('window.NegoWorkbench.getState().selected.includes("D")')
    keys=ui.evaluate('window.__trustedKeys');assert any(k['key']=='Enter' and k['isTrusted'] for k in keys)
    ui.note('native_keyboard_selects_enterprise',agent_id='D',keys=keys,ui=ui.state())
    # Clicking a graph relation is independently a route to the same exact event.
    edge='[...document.querySelectorAll("#relationship-graph path[role=button]")].find(e=>e.getAttribute("aria-label").includes("事件'+str(event_seq)+'"))'
    ui.wait('!!'+edge)
    ui.evaluate('const e='+edge+';e.dispatchEvent(new MouseEvent("click",{bubbles:true}));return true;')
    ui.wait(f'window.NegoWorkbench.getState().event_seq==={event_seq}')
    ui.capture('relationship-to-same-trade')
    assert '资源方向：D → C' in ui.evaluate('document.querySelector("#event-detail").textContent')
    return {'session_id':sid,'event_seq':event_seq,'cycle_point_to_trade':True,'graph_to_trade':True,'native_keyboard_enterprise':True}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('exe','runtime-root','evidence-dir','expected'):p.add_argument('--'+name,required=True)
    p.add_argument('--replay')
    args=p.parse_args()
    def wrapped(ui):ui.expected=args.expected;return exercise(ui)
    print(json.dumps(run(args,exercise_fn=wrapped),ensure_ascii=False,indent=2))
