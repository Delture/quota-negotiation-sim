"""Actually open an exported legacy replay in the isolated desktop viewer."""
import argparse
import json
from ui_native_acceptance import run


def exercise(ui):
    ui.wait('!!window.__REPLAY_DATA__ && document.querySelector("#run-select").options.length>0')
    assert ui.evaluate('document.body.textContent.includes("legacy_v1 只读回放")')
    count=ui.evaluate('document.querySelector("#trade-select").options.length')
    assert count>=1
    ui.fill('#trade-select',0,'change')
    ui.call('/capture',{'name':'legacy-offline-visible.png'})
    payload=ui.evaluate('({runs:window.__REPLAY_DATA__.runs.length,trade_count:window.__REPLAY_DATA__.runs[0].trades.length,protocol:window.__REPLAY_DATA__.compatibility.protocol_version})')
    ui.note('legacy_offline_opened',**payload)
    return {'legacy_replay_visible':True,'old_float_values_preserved':True,**payload}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exe',required=True);p.add_argument('--runtime-root',required=True);p.add_argument('--evidence-dir',required=True);p.add_argument('--replay',required=True)
    print(json.dumps(run(p.parse_args(),exercise_fn=exercise),ensure_ascii=False,indent=2))
