"""Two desktop launches verify connection lifecycle and original-version recovery.

The process-owned HTTP fake gateway stays alive across both desktop launches.
All product mutations use the rendered controls. API requests only read evidence.
This is project acceptance-bridge interaction, not physical keyboard verification.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths
from ui_native_acceptance import run
from ui_g11_acceptance import gateway, ready, close, save, create_connection, economic_config, import_config


def pick_connection(ui, name):
    ui.evaluate('const button=[...document.querySelectorAll("#connection-list button")].find(b=>b.querySelector("strong").textContent===' + json.dumps(name) + ');if(!button)throw Error("connection not listed");button.click();return true;')


def first_launch(ui, control, url):
    ready(ui)
    original = create_connection(ui, control, url, 'g11-original-version-one')
    cid = original['connection_id']
    config = economic_config('原版本恢复：主场次')
    config['run'].update(cycle_limit=4, interval_ms=50)
    config['agents'][0]['policy'] = {'kind': 'model', 'connection_id': cid, 'connection_version': 1}
    sid = import_config(ui, config, 'original-v1', start=False)
    ui.click('#run-step')
    ui.wait('document.querySelector("#run-status").textContent==="已暂停" && window.NegoWorkbench.getState().latest_cycle===1')
    assert len(control.snapshot()) == 1
    original_snapshot = ui.fetch('/api/v2/sessions/' + sid)
    original_events = ui.fetch('/api/v2/sessions/' + sid + '/events?limit=500')['events']
    ui.click('#connections-open');pick_connection(ui, original['name'])
    before = len(control.snapshot())
    ui.fill('#connection-model', 'g11-edited-version-two')
    ui.click('#connection-save')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已保存版本 2")')
    edited = ui.fetch('/api/v2/connections/' + cid)
    assert edited['connection_version'] == 2 and len(control.snapshot()) == before
    assert ui.fetch('/api/v2/sessions/' + sid)['model_bindings']['A']['connection_version'] == 1
    ui.click('#connection-copy')
    ui.wait('document.querySelector("#connection-result").textContent.includes("已复制非秘密设置")')
    copy = next(c for c in ui.fetch('/api/v2/connections')['connections'] if c['name'] == original['name'] + ' 副本')
    assert copy['connection_id'] != cid and copy['connection_version'] == 1
    assert copy['model'] == edited['model'] and copy['base_url'] == edited['base_url']
    assert copy['cost_summary']['attempts'] == 0 and copy['last_test'] is None
    ui.click('#connection-disable')
    ui.wait('document.querySelector("#connection-disable").textContent==="启用连接"')
    assert ui.fetch('/api/v2/connections/' + copy['connection_id'])['disabled']
    ui.click('#connection-disable')
    ui.wait('document.querySelector("#connection-disable").textContent==="停用连接"')
    ui.click('#connection-delete')
    ui.wait('document.querySelector("#connection-result").textContent.includes("未使用连接已删除")')
    assert copy['connection_id'] not in {c['connection_id'] for c in ui.fetch('/api/v2/connections')['connections']}
    assert len(control.snapshot()) == before
    pick_connection(ui, original['name']);ui.click('#connection-disable')
    ui.wait('document.querySelector("#connection-disable").textContent==="启用连接"')
    assert ui.fetch('/api/v2/connections/' + cid + '?version=1')['disabled']
    ui.click('#connection-disable')
    ui.wait('document.querySelector("#connection-disable").textContent==="停用连接"')
    ui.capture('connection-lifecycle-current-v2')
    # Explicitly binding a separate not-started run changes only its binding.
    pending_config = deepcopy(config);pending_config['name'] = '显式重绑定：未开始场次'
    pending = import_config(ui, pending_config, 'pending-rebind', start=False)
    initial = ui.fetch('/api/v2/sessions/' + pending)
    ui.click('#model-rebind-open')
    ui.fill('#rebind-existing-connection', cid, 'change')
    ui.click('#rebind-existing')
    ui.wait('document.querySelector("#rebind-result").textContent.includes("没有发起模型请求")')
    rebound = ui.fetch('/api/v2/sessions/' + pending)
    assert rebound['status'] == 'created' and rebound['state'] == initial['state']
    assert rebound['config'] == initial['config']
    assert rebound['model_bindings']['A']['connection_version'] == 2
    assert rebound['mixed_configuration'] and len(control.snapshot()) == before
    ui.capture('explicit-rebind-created-no-request')
    close(ui, '#rebind-dialog')
    result = {'session_id': sid, 'connection_id': cid, 'original_model': original['model'],
              'original_snapshot': original_snapshot, 'original_events': original_events,
              'pending_session_id': pending, 'pending_rebound': rebound,
              'requests_before_restart': len(control.snapshot()), 'copy_connection_id': copy['connection_id']}
    assert not ui.evaluate('window.__g11Errors')
    save(ui, 'connection-version-first-launch.json', result)
    return result


def second_launch(ui, control, saved):
    ready(ui)
    sid, cid = saved['session_id'], saved['connection_id']
    before = len(control.snapshot())
    assert before == saved['requests_before_restart'], 'Restart sent a model request'
    ui.fill('#session-select', sid, 'change')
    ui.wait('window.NegoWorkbench.getState().session_id===' + json.dumps(sid))
    current = ui.fetch('/api/v2/sessions/' + sid)
    assert current['state'] == saved['original_snapshot']['state']
    assert current['config'] == saved['original_snapshot']['config']
    assert ui.fetch('/api/v2/connections/' + cid + '?version=1')['status'] == 'credentials_required'
    assert ui.fetch('/api/v2/connections/' + cid)['status'] == 'credentials_required'
    ui.click('#model-rebind-open')
    ui.click('[data-restore-connection="' + cid + '"][data-restore-version="1"]')
    ui.wait('document.querySelector("#connections-dialog").open && document.querySelector("#connection-editor-title").textContent.includes("所选版本 1")')
    assert ui.evaluate('document.querySelector("#connection-save").disabled && document.querySelector("#connection-model").disabled')
    assert ui.evaluate('document.querySelector("#connection-model").value') == saved['original_model']
    ui.capture('restart-original-version-credentials-entry')
    ui.click('#connection-credentials')
    ui.wait('document.querySelector("#connection-result").textContent.includes("版本 1 的本次凭据已补填")')
    assert len(control.snapshot()) == before
    assert ui.fetch('/api/v2/connections/' + cid + '?version=1')['ready']
    assert not ui.fetch('/api/v2/connections/' + cid)['ready'], 'Filling v1 must not activate v2'
    after_fill = ui.fetch('/api/v2/sessions/' + sid)
    assert after_fill['state'] == current['state'] and after_fill['config'] == current['config']
    assert after_fill['model_bindings'] == current['model_bindings']
    events = ui.fetch('/api/v2/sessions/' + sid + '/events?limit=500')['events']
    assert events == saved['original_events']
    ui.click('#connection-return');close(ui, '#rebind-dialog')
    ui.click('#run-step')
    ui.wait('document.querySelector("#run-status").textContent==="已暂停" && window.NegoWorkbench.getState().latest_cycle===2')
    assert len(control.snapshot()) == before + 1
    assert control.snapshot()[-1]['body']['model'] == saved['original_model']
    data = ui.export('json', 'original-version-resumed')
    assert not data['session']['mixed_configuration']
    assert data['events'][:len(events)] == events
    ui.capture('original-version-resumed-with-unchanged-history')
    result = {'session_id': sid, 'connection_id': cid, 'restored_version': 1,
              'current_version': 2, 'http_requests_after_resume': len(control.snapshot()),
              'no_auto_call_on_restart_or_credentials': True, 'history_unchanged': True,
              'model_received': control.snapshot()[-1]['body']['model'],
              'physical_keyboard_verified': False, 'javascript_errors': ui.evaluate('window.__g11Errors')}
    assert not result['javascript_errors']
    save(ui, 'connection-version-restart.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe', required=True)
    parser.add_argument('--runtime-root', required=True)
    parser.add_argument('--evidence-dir', required=True)
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime=args.runtime_root).activate()
    root = paths.directory(args.evidence_dir)
    if (root / 'first').exists() or (root / 'restart').exists():
        raise FileExistsError('Use a new evidence directory for this two-launch experiment')
    args.replay = None
    result = {}
    with gateway() as (control, url):
        try:
            first_args = deepcopy(args);first_args.evidence_dir = str(root / 'first')
            result['first'] = run(first_args, lambda ui: first_launch(ui, control, url))
            second_args = deepcopy(args);second_args.evidence_dir = str(root / 'restart')
            result['restart'] = run(second_args, lambda ui: second_launch(ui, control, result['first']['result']))
            result['passed'] = all(result[key]['status'] == 'passed' for key in ('first', 'restart'))
        finally:
            (root / 'fake-http-requests.json').write_text(json.dumps(control.snapshot(), ensure_ascii=False, indent=2), encoding='utf-8')
            (root / 'two-launch-report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'evidence': str(root), 'passed': result['passed']}, ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
