"""Normal-entry UI acceptance inside the actual Go desktop WebView, never a substitute page."""
import argparse
from datetime import datetime,timezone
import json
import re
from pathlib import Path
import sys
import time
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from ui_desktop_probe import probe
from recompute_export import verify


def exercise(page,record,evidence,paths):
    steps=[]
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    def note(name,**data):
        steps.append({'step':name,'timestamp':datetime.now(timezone.utc).isoformat(),**data})
        (evidence/'interaction.json').write_text(json.dumps({'steps':steps,'javascript_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
    def click(selector):
        page.locator(selector).click(timeout=15000)
        note('click',selector=selector)
    def fill(selector,value):
        page.locator(selector).fill(str(value))
        note('fill',selector=selector,value=str(value))
    def state():return page.evaluate('window.NegoWorkbench.getState()')
    def screenshot(name):
        target=evidence/(name+'.png')
        page.screenshot(path=str(target),full_page=True)
        note('screenshot',path=str(target),ui=state())
    def ready():
        page.wait_for_function('!!window.NegoWorkbench',timeout=20000)
        page.locator('#connection-status').filter(has_text='已连接').wait_for(timeout=20000)
    def close_dialog(selector):
        page.locator(selector+' .dialog-header button').click()
    def new_scene(count):
        if not page.locator('#scenario-dialog').is_visible():click('#new-scenario')
        page.locator('#preset-count').select_option(str(count))
        click('#preset-load')
        page.wait_for_function('(n)=>document.querySelectorAll("#config-agents tbody tr").length===n',arg=count)
        fill('#config-cycle-limit','')
        fill('#config-interval',250)
        click('#config-validate')
        page.locator('#config-create').wait_for(state='visible')
        click('#config-create')
        page.wait_for_function('window.NegoWorkbench.getState().session_id!==undefined')
        click('#run-start')
        page.wait_for_function('window.NegoWorkbench.getState().latest_cycle>=7',timeout=30000)
        click('#run-pause')
        page.wait_for_function('document.querySelector("#run-status").textContent.includes("暂停") && !document.querySelector("#run-step").disabled',timeout=15000)
        old=state()['latest_cycle']
        click('#run-step')
        page.wait_for_function('(c)=>window.NegoWorkbench.getState().latest_cycle===c+1 && !document.querySelector("#run-step").disabled',arg=old,timeout=15000)
        after=state()['latest_cycle']
        assert after==old+1
        screenshot('agents-'+str(count)+'-paused-step')
        click('#run-resume')
        page.wait_for_function('(c)=>window.NegoWorkbench.getState().latest_cycle>c',arg=after,timeout=10000)
        click('#run-stop')
        page.wait_for_function('document.querySelector("#run-status").textContent.includes("结束")||document.querySelector("#run-status").textContent.includes("取消")',timeout=10000)
        result=state();note('continuous_controls_passed',agent_count=count,before_step=old,after_step=after,ui=result)
        return result['session_id']
    def import_scene(filename):
        click('#new-scenario')
        page.locator('#scenario-file').set_input_files(str(ROOT/'scenarios'/filename))
        page.wait_for_function('(n)=>document.querySelector("#config-name").value===n',arg=filename.removeprefix('acceptance-').removesuffix('.json'))
        click('#config-validate');click('#config-create');click('#run-start')
        page.wait_for_function('document.querySelector("#run-status").textContent.includes("完成")',timeout=30000)
        note('imported_fixture_completed',filename=filename,ui=state())
        return state()['session_id']
    def export(format,label):
        with page.expect_download(timeout=30000) as pending:
            click('#export-'+format)
        download=pending.value
        target=evidence/(label+'.'+format)
        download.save_as(str(target))
        note('download',format=format,path=str(target),ui=state())
        if format=='json':
            data=json.loads(target.read_text(encoding='utf-8'))
            checked=verify(data)
            (evidence/(label+'-recomputed.json')).write_text(json.dumps(checked,ensure_ascii=False,indent=2),encoding='utf-8')
            note('independent_recompute',**checked)
            return data
        return str(target)
    ready()
    ids=[new_scene(n) for n in (2,5,8)]
    guide_id=import_scene('acceptance-guide-cut85.json')
    data=export('json','guide-run')
    export('csv','guide-metrics')
    html=export('html','guide-offline')
    trade=next(e for e in data['events'] if e['type']=='trade' and e['payload']['buyer_id']=='C' and e['payload']['seller_id']=='D' and e['payload']['qty']==2)
    fill('#agent-search','C')
    page.locator('#agent-list .agent-row button').filter(has=page.locator('.agent-id',has_text=re.compile('^C$'))).click()
    page.locator('#event-selected-only').uncheck()
    page.locator('#event-kind').select_option('trade')
    page.locator('#event-list button').filter(has=page.locator('.event-seq',has_text=re.compile(r'#'+str(trade['seq'])+r'$'))).click()
    page.wait_for_function('(seq)=>window.NegoWorkbench.getState().event_seq===seq',arg=trade['seq'])
    assert '125.00' in page.locator('#event-detail').inner_text()
    assert '79.00' in page.locator('#event-detail').inner_text()
    assert page.locator('#chart-resource svg').count()==1
    assert page.locator('#chart-bill svg').count()==1
    assert page.locator('#chart-utility svg').count()==1
    screenshot('guide-trade-three-charts')
    note('guide_trade_linked',session_id=guide_id,event_seq=trade['seq'],expected=trade['payload']['after'])
    click('#return-live')
    budget_id=import_scene('acceptance-budget-block.json')
    budget=export('json','budget-run')
    blocked=next(e for e in budget['events'] if e['type']=='blocked' and e['payload'].get('code')=='budget_exceeded')
    page.locator('#event-selected-only').uncheck()
    page.locator('#event-kind').select_option('blocked')
    page.locator('#event-list button').filter(has=page.locator('.event-seq',has_text=re.compile(r'#'+str(blocked['seq'])+r'$'))).click()
    page.wait_for_function('(seq)=>window.NegoWorkbench.getState().event_seq===seq',arg=blocked['seq'])
    screenshot('budget-accepted-blocked')
    note('budget_block_linked',session_id=budget_id,event_seq=blocked['seq'])
    click('#return-live')
    # Narrow layout and keyboard: DOM controls remain available, chart points are focusable.
    page.set_viewport_size({'width':760,'height':900})
    screenshot('narrow-three-charts')
    assert page.locator('#chart-resource').is_visible() and page.locator('#chart-bill').is_visible() and page.locator('#chart-utility').is_visible()
    page.locator('#granularity').focus();page.keyboard.press('ArrowDown');page.keyboard.press('Enter')
    note('keyboard_sampling',value=page.locator('#granularity').input_value())
    page.set_viewport_size({'width':1440,'height':900})
    click('#new-scenario');click('#intake-open')
    page.wait_for_function('!document.querySelector("#intake-confirm").disabled')
    fill('#intake-input','本次按所选合成示例演练，资源是配额，交付时段slot_1，预算采用模型总账单上限。')
    click('#intake-send')
    page.wait_for_function('document.querySelector("#intake-messages").textContent.includes("本次按所选合成示例")')
    click('#intake-confirm');click('#intake-generate')
    page.locator('#intake-dialog').wait_for(state='hidden')
    click('#config-create');click('#run-step')
    page.wait_for_function('window.NegoWorkbench.getState().latest_cycle>=1 && !document.querySelector("#run-step").disabled',timeout=15000)
    screenshot('intake-confirmed-created-run')
    intake_session=state()['session_id']
    note('intake_confirmed_run',session_id=intake_session)
    if errors:raise AssertionError(errors)
    return {'session_ids':ids,'guide_session':guide_id,'budget_session':budget_id,'intake_session':intake_session,
            'guide_event_seq':trade['seq'],'offline_html':html,'javascript_errors':errors,'steps':len(steps)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True)
    parser.add_argument('--runtime-root',required=True)
    parser.add_argument('--evidence-dir',required=True)
    parser.add_argument('--inspect-port',type=int,default=9340)
    args=parser.parse_args()
    print(json.dumps(probe(args.exe,args.runtime_root,args.evidence_dir,args.inspect_port,interaction=exercise),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
