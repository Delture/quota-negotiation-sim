"""WebView device-scale acceptance at 1.25 and 1.5 with CSS zoom fixed at 1.

Uses one immutable offline export and identical window sizes for both launches.
The acceptance-only Chromium flag affects this WebView process; no Windows DPI,
registry, service, or global environment setting is changed. A passing report
establishes devicePixelRatio/rendering scale, not an OS settings change.
"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run


def viewport(ui,expected):
    values=ui.evaluate('''return {device_pixel_ratio:devicePixelRatio,inner_width:innerWidth,inner_height:innerHeight,
      client_width:document.documentElement.clientWidth,scroll_width:document.documentElement.scrollWidth,
      html_css_zoom:getComputedStyle(document.documentElement).zoom,body_css_zoom:getComputedStyle(document.body).zoom,
      visual_viewport_scale:visualViewport?.scale??null};''')
    assert abs(float(values['device_pixel_ratio'])-float(expected))<0.001,values
    assert all(values[key] in ('1','normal') for key in ('html_css_zoom','body_css_zoom')),values
    assert values['scroll_width']<=values['client_width']+2,values
    return values


def reachable(ui,selector):
    values=ui.evaluate('''return new Promise(resolve=>{const e=document.querySelector('''+json.dumps(selector)+''');
      if(!e){resolve({exists:false});return;}e.scrollIntoView({block:'center',inline:'nearest'});
      requestAnimationFrame(()=>requestAnimationFrame(()=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
      const hit=document.elementFromPoint(x,y),style=getComputedStyle(e);
      resolve({exists:true,disabled:e.disabled,hidden:e.hidden,width:r.width,height:r.height,font_px:parseFloat(style.fontSize),
        in_view:x>=0&&y>=0&&x<innerWidth&&y<innerHeight,center_hit:!!hit&&(hit===e||e.contains(hit))});}));});''')
    assert values['exists'] and not values['disabled'] and not values['hidden'],(selector,values)
    assert values['width']>0 and values['height']>=20 and values['font_px']>=12,(selector,values)
    assert values['in_view'] and values['center_hit'],(selector,values)
    return {'selector':selector,**values}


def exercise(ui,scale):
    ui.wait('!!window.NegoWorkbench && document.querySelector("#connection-status").textContent.includes("离线回放")')
    ui.evaluate('window.__scaleErrors=[];window.addEventListener("error",e=>window.__scaleErrors.push(e.message));window.addEventListener("unhandledrejection",e=>window.__scaleErrors.push(String(e.reason)));return true;')
    identity=ui.evaluate('({session_id:window.__NEGO_REPLAY__.session.id,config_hash:window.__NEGO_REPLAY__.session.config.config_hash,last_seq:window.__NEGO_REPLAY__.session.last_seq})')
    assert ui.evaluate('document.querySelector("#run-start").disabled')
    layouts=[]
    for width,height in ((1366,768),(1920,1080)):
        ui.call('/resize',{'width':width,'height':height})
        ui.wait('document.documentElement.clientWidth>500')
        controls=[]
        for name in ('negotiation','relations','allocation'):
            selector='#view-'+name;controls.append(reachable(ui,selector));ui.click(selector)
            ui.wait('document.querySelector('+json.dumps(selector)+').getAttribute("aria-pressed")==="true"')
            viewport(ui,scale)
        controls.append(reachable(ui,'#replay-first'));ui.click('#replay-first')
        ui.wait('window.NegoWorkbench.getState().cursor===window.NegoWorkbench.getState().initial_seq')
        initial=ui.state()['cursor']
        controls.append(reachable(ui,'#replay-next'));ui.click('#replay-next')
        ui.wait('window.NegoWorkbench.getState().cursor>'+str(initial)+' && document.querySelector("#allocation-results").textContent.includes("游标 #"+window.NegoWorkbench.getState().cursor)')
        controls.append(reachable(ui,'#return-live'));ui.click('#return-live')
        ui.wait('window.NegoWorkbench.getState().cursor===null')
        for selector in ('#export-json','#export-csv','#export-html','#agent-search'):
            controls.append(reachable(ui,selector))
        ui.click('#view-allocation');ui.evaluate('window.scrollTo(0,0);return true;')
        row={'requested_window_width':width,'requested_window_height':height,'scale':scale,
             'actual':viewport(ui,scale),'controls':controls,'passed':True}
        ui.capture('webview-scale-'+scale.replace('.','_')+'-'+str(width)+'x'+str(height))
        layouts.append(row)
    errors=ui.evaluate('window.__scaleErrors');assert not errors,errors
    result={'passed':True,'identity':identity,'requested_device_scale':scale,'layouts':layouts,
            'css_zoom_fixed_at_one':True,'system_dpi_modified':False,'system_dpi_transition_tested':False,
            'scope':'Chromium WebView device scale factor, asserted through actual devicePixelRatio; no OS DPI settings change',
            'javascript_errors':errors}
    (ui.evidence/'device-scale-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe',required=True);parser.add_argument('--runtime-root',required=True)
    parser.add_argument('--evidence-dir',required=True);parser.add_argument('--replay',required=True)
    args=parser.parse_args()
    paths=RuntimePaths.create(runtime=args.runtime_root).activate()
    root=paths.directory(args.evidence_dir);replay=paths.checked(args.replay)
    if any((root/name).exists() for name in ('scale-125','scale-150')):raise FileExistsError('Use a fresh evidence directory')
    before=hashlib.sha256(replay.read_bytes()).hexdigest()
    report={'replay_path':str(replay),'replay_sha256':before,'system_settings_changed':False,'launches':{}}
    try:
        for scale,label in (('1.25','scale-125'),('1.5','scale-150')):
            launch=deepcopy(args);launch.device_scale=scale
            launch.runtime_root=str(paths.runtime/label);launch.evidence_dir=str(root/label)
            report['launches'][label]=run(launch,lambda ui,value=scale:exercise(ui,value))
        identities=[row['result']['identity'] for row in report['launches'].values()]
        assert identities[0]==identities[1],'different data between scales'
        report['replay_unchanged']=hashlib.sha256(replay.read_bytes()).hexdigest()==before
        assert report['replay_unchanged']
        report['passed']=all(row['status']=='passed' and row['result']['passed'] for row in report['launches'].values())
    except BaseException:
        report['passed']=False
        raise
    finally:(root/'device-scale-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'evidence':str(root),'passed':report['passed']},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
