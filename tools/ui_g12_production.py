"""Hold two ordinary EXE launches for independent Computer Use D01 acceptance.

No inspection bridge or browser scripting. Native input is supplied separately.
The loopback API uses a PUBLIC synthetic canary, never a user credential. Its
value lives in this source file and must not be copied into ready/finish reports.
Only the native UI creates connections, scenarios, runs, and exports.
"""
from __future__ import annotations
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from runtime_paths import RuntimePaths
from ui_desktop_probe import process_snapshot, descendants, matching_processes, verify_profile, close_own_window
from window_capture_probe import capture_window
from ui_g12_connections import gateway, scan_secrets
from recompute_energy_export import verify as verify_energy

# Public test input; not a secret, not accepted by any real service.
PUBLIC_SYNTHETIC_KEY = 'g12-production-public-canary-20261206'


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def database_summary(path):
    # Application is closed and checkpointed before this immutable read.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        sessions = []
        for sid, status, config, state in db.execute('SELECT id,status,config,state FROM v2_sessions ORDER BY id'):
            config, state = json.loads(config), json.loads(state)
            sessions.append({'id': sid, 'status': status, 'model_version': config['model_version'],
                             'cycle': state['cycle'], 'trade_count': state['trade_count'],
                             'config_hash': config['config_hash'],
                             'state_sha256': hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()})
        attempts = [json.loads(row[0]) for row in db.execute('SELECT data FROM g11_connection_attempts ORDER BY id')]
        connections = [json.loads(row[0]) for row in db.execute('SELECT config FROM g11_connection_versions')]
        return {'sessions': sessions, 'attempt_count': len(attempts),
                'attempts': [{key: row.get(key) for key in ('owner_kind', 'connection_id', 'connection_version',
                    'status', 'max_retries', 'http_status', 'http_sent')} for row in attempts],
                'real_api_key_connection_saved': any(c.get('auth_mode') == 'api_key' and not c.get('fake_gateway') for c in connections),
                'integrity_check': db.execute('PRAGMA integrity_check').fetchone()[0]}


def validate_exports(paths, claims):
    downloads = paths.runtime / 'downloads'
    files = {p.resolve() for p in downloads.rglob('*') if p.is_file()} if downloads.exists() else set()
    for name in claims.get('export_paths', []):
        files.add(paths.checked(name))
    candidates = []
    for file in sorted(files):
        if file.suffix.lower() != '.json':
            continue
        try:
            data = json.loads(file.read_text(encoding='utf-8-sig'))
        except (ValueError, OSError):
            continue
        if isinstance(data, dict) and data.get('session', {}).get('config', {}).get('model_version') == 'electricity_single_slot_v1':
            candidates.append((file, data))
    assert candidates, 'No actual electricity JSON download found'
    csv_files = [p for p in sorted(files) if p.suffix.lower() == '.csv']
    html_files = [p for p in sorted(files) if p.suffix.lower() == '.html']
    assert csv_files and html_files, 'Native export must save JSON, CSV and HTML'
    results = []
    for json_file, data in candidates:
        assert data.get('events') and any(e['type'] == 'trade' for e in data['events'])
        match = None
        for csv_file in csv_files:
            try:
                verified = verify_energy(data, csv_file.read_text(encoding='utf-8-sig'))
                if verified.get('verified'):
                    match = (csv_file, verified)
                    break
            except (AssertionError, ValueError, KeyError, TypeError):
                continue
        assert match, 'No CSV independently matches native JSON export'
        html_match = None
        for html_file in html_files:
            raw = html_file.read_text(encoding='utf-8-sig')
            marker = 'window.__NEGO_REPLAY__='
            if marker not in raw:
                continue
            try:
                embedded, _ = json.JSONDecoder().raw_decode(raw.split(marker, 1)[1])
            except ValueError:
                continue
            if embedded == data:
                html_match = html_file
                break
        assert html_match, 'HTML download must embed same cursor and payload as JSON'
        results.append({'session_id': data['session']['id'], 'cursor': data.get('next_cursor'),
                        'json': str(json_file), 'json_sha256': sha(json_file),
                        'csv': str(match[0]), 'csv_sha256': sha(match[0]),
                        'html': str(html_match), 'html_sha256': sha(html_match),
                        'independent_recompute': match[1]})
    return results


def launch(exe, paths, evidence, control, url, phase, expected_sessions=None, timeout=1800):
    evidence.mkdir()
    manifest = exe.parent / 'build-manifest.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    command = [str(exe), '--workspace', str(paths.workspace), '--runtime-root', str(paths.runtime)]
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    before_requests = len(control.snapshot())
    report = {'command': command, 'phase': phase, 'method': 'ordinary_EXE_native_Computer_Use_no_bridge',
              'artifact_sha256': sha(exe), 'build_manifest_sha256': sha(manifest),
              'runtime_sha256': meta['runtime_sha256'], 'status': 'running', 'started_at': time.time()}
    tracked = []
    with (evidence / 'stdout.log').open('w', encoding='utf-8') as out, (evidence / 'stderr.log').open('w', encoding='utf-8') as err:
        process = subprocess.Popen(command, cwd=exe.parent, env=env, stdout=out, stderr=err,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        report['desktop_pid'] = process.pid
        try:
            end = time.monotonic() + 40
            while time.monotonic() < end:
                tracked = descendants(process_snapshot(env), process.pid)
                if any(r['Name'].lower() == 'msedgewebview2.exe' and '--type=renderer' in (r.get('CommandLine') or '') for r in tracked):
                    break
                if process.poll() is not None:
                    raise RuntimeError('Desktop exited early')
                time.sleep(.2)
            else:
                raise TimeoutError('No WebView renderer')
            report['webview_paths'] = verify_profile(tracked, paths, paths.runtime / 'webview')
            assert all('--remote-debugging' not in (r.get('CommandLine') or '') for r in tracked)
            assert not list((paths.runtime / 'webview').rglob('DevToolsActivePort'))
            report['startup_capture'] = capture_window(process.pid, evidence / 'normal-start.png')
            required = (['connection_test_success_observed', 'energy_created_via_ui', 'run_completed_observed',
                         'trade_replay_observed', 'json_csv_html_exported_via_ui'] if phase == 'first' else
                        ['saved_session_reopened', 'state_preserved_observed', 'credentials_absent_and_disabled_observed'])
            ready = {'phase': phase, 'desktop_pid': process.pid, 'command': command,
                     'fixture': {'base_url': url, 'model': 'g12-real-type-fixture', 'auth_mode': 'api_key',
                                 'fake_gateway': False, 'key_source': 'PUBLIC_SYNTHETIC_KEY in tools/ui_g12_production.py'},
                     'download_root': str(paths.runtime / 'downloads'), 'required_claims': required,
                     'finish_path': str(evidence / 'finish.json'),
                     'instruction': 'Use native Computer Use only. Record observed claims and screenshots; do not record key input.'}
            save(evidence / 'ready.json', ready)
            print(json.dumps({'ready': str(evidence / 'ready.json'), 'phase': phase, 'desktop_pid': process.pid}), flush=True)
            end = time.monotonic() + timeout
            while not (evidence / 'finish.json').exists():
                if process.poll() is not None:
                    raise RuntimeError('Window closed before finish handoff')
                if time.monotonic() > end:
                    raise TimeoutError('Native input handoff did not finish')
                time.sleep(.2)
            claims = json.loads((evidence / 'finish.json').read_text(encoding='utf-8'))
            assert claims.get('verified') is True
            assert all(claims.get(key) is True for key in required), required
            report['verification'] = claims
            report['final_capture'] = capture_window(process.pid, evidence / 'normal-final.png')
            close_own_window(process.pid)
            process.wait(timeout=15)
            assert process.returncode == 0
            summary = database_summary(paths.runtime / 'negotiation-v2.db')
            report['database'] = summary
            assert summary['integrity_check'] == 'ok' and summary['real_api_key_connection_saved']
            assert len(summary['sessions']) >= 1
            assert any(s['model_version'] == 'electricity_single_slot_v1' and s['cycle'] >= 7 and s['trade_count'] >= 1 for s in summary['sessions'])
            assert summary['attempt_count'] == 1 and all(a['owner_kind'] == 'connection_test' and a['max_retries'] == 0 for a in summary['attempts'])
            report['request_delta'] = len(control.snapshot()) - before_requests
            assert report['request_delta'] == (1 if phase == 'first' else 0)
            if expected_sessions is not None:
                assert summary['sessions'] == expected_sessions, 'Restart changed committed state/configuration'
            if phase == 'first':
                report['exports'] = validate_exports(paths, claims)
            report['status'] = 'passed'
        except BaseException as exc:
            report.update(status='failed', error=type(exc).__name__ + ': ' + str(exc))
            raise
        finally:
            if process.poll() is None:
                close_own_window(process.pid)
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate(); process.wait(timeout=10)
                    report['forced_termination'] = True
                    report['status'] = 'failed'
            report['exit_code'] = process.returncode
            end = time.monotonic() + 12
            while True:
                remaining = matching_processes(process_snapshot(env), tracked)
                if not remaining or time.monotonic() >= end:
                    break
                time.sleep(.2)
            report['remaining_owned_pids'] = [r['ProcessId'] for r in remaining]
            report['artifact_unchanged'] = sha(exe) == report['artifact_sha256'] == meta['artifacts'][exe.name]
            report['finished_at'] = time.time()
            if remaining or not report['artifact_unchanged']:
                report['status'] = 'failed'
            save(evidence / 'report.json', report)
    assert report['status'] == 'passed', report.get('error')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('exe', 'runtime-root', 'evidence-dir'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime=args.runtime_root).activate()
    exe = paths.checked(args.exe)
    assert exe.name == 'NegoAgent-v2.0.exe', 'D01 requires ordinary production EXE'
    evidence = paths.directory(args.evidence_dir)
    if any(evidence.iterdir()) or (paths.runtime / 'negotiation-v2.db').exists():
        raise FileExistsError('Use fresh runtime and evidence directories')
    report = {'method': 'D01 ordinary production EXE two native launches with loopback fixture',
              'public_synthetic_canary': True, 'remote_service_tested': False, 'tool_sha256': sha(__file__), 'passed': False}
    with gateway() as (control, url):
        control.key = PUBLIC_SYNTHETIC_KEY
        try:
            report['first'] = launch(exe, paths, evidence / 'first', control, url, 'first', timeout=args.timeout)
            report['restart'] = launch(exe, paths, evidence / 'restart', control, url, 'restart',
                                       report['first']['database']['sessions'], args.timeout)
            requests = control.snapshot()
            assert len(requests) == 1 and all(row['key_matches'] and row['max_tokens'] <= 256 and
                row['path'] == '/v1/chat/completions' and row['model'] == 'g12-real-type-fixture' for row in requests)
            save(evidence / 'fixture-requests.json', requests)
            save(evidence / 'production-desktop-report.json', report)
            report['secret_scan'] = scan_secrets(paths.runtime, evidence, (PUBLIC_SYNTHETIC_KEY,))
            report['passed'] = report['secret_scan']['passed']
        finally:
            save(evidence / 'fixture-requests.json', control.snapshot())
            save(evidence / 'production-desktop-report.json', report)
    print(json.dumps({'passed': report['passed'], 'evidence': str(evidence)}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
