"""Hold an ordinary EXE for one authorized native-UI supplier smoke request.

Scan values arrive over stdin and remain in memory. This tool never sends model
requests or enters credentials; native input performs the explicit UI action.
"""
from contextlib import closing
import argparse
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
from ui_g12_connections import scan_secrets
from window_capture_probe import capture_window


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def database_result(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as database:
        return {
            'integrity_check': database.execute('PRAGMA integrity_check').fetchone()[0],
            'sessions': database.execute('SELECT count(*) FROM v2_sessions').fetchone()[0],
            'attempts': [json.loads(row[0]) for row in database.execute('SELECT data FROM g11_connection_attempts ORDER BY rowid')],
            'operations': [json.loads(row[0]) for row in database.execute('SELECT result FROM g12_connection_test_operations ORDER BY rowid')],
            'tests': [json.loads(row[0]) for row in database.execute('SELECT result FROM g11_connection_tests ORDER BY rowid')],
            'configs': [json.loads(row[0]) for row in database.execute('SELECT config FROM g11_connection_versions ORDER BY rowid')],
            'bindings': database.execute('SELECT count(*) FROM g11_bindings').fetchone()[0],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('exe', 'runtime-root', 'evidence-dir', 'base-url', 'model'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime=args.runtime_root).activate()
    evidence = paths.checked(args.evidence_dir)
    if evidence.exists() or (paths.runtime / 'negotiation-v2.db').exists():
        raise FileExistsError('Use fresh remote runtime and evidence directories')
    incoming = json.loads(sys.stdin.buffer.readline())
    scan_values = tuple(incoming['scan_values'])
    del incoming
    assert scan_values and all(isinstance(value, str) and len(value) >= 8 for value in scan_values)
    exe = paths.checked(args.exe)
    assert exe.name == 'NegoAgent-v2.0.exe'
    manifest = exe.parent / 'build-manifest.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    assert sha(exe) == meta['artifacts'][exe.name]
    evidence.mkdir(parents=True)
    def redact(value):
        if isinstance(value, str):
            for secret in scan_values:
                value = value.replace(secret, '[REDACTED]')
            return value
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {redact(key): redact(item) for key, item in value.items()}
        return value
    def save(name, value):
        (evidence / name).write_text(json.dumps(redact(value), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    command = [str(exe), '--workspace', str(paths.workspace), '--runtime-root', str(paths.runtime)]
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    report = {
        'format': 'nego_g12_authorized_remote_smoke_v1',
        'method': 'ordinary_EXE_native_UI_single_explicit_supplier_generation',
        'command': command, 'artifact_sha256': sha(exe),
        'build_manifest_sha256': sha(manifest), 'runtime_sha256': meta['runtime_sha256'],
        'tool_sha256': sha(__file__),
        'scan_tool_sha256': sha(ROOT / 'tools/ui_g12_connections.py'),
        'target_base_url': args.base_url, 'target_model': args.model,
        'authorization': 'current user explicitly supplied target-specific credentials; memory only',
        'started_at': time.time(), 'status': 'running', 'passed': False,
        'remote_service_tested': False, 'enterprise_data_included': False,
        'credentials_recorded': False,
    }
    save('report.json', report)
    tracked = []
    process = None
    try:
        with (evidence / 'stdout.log').open('w', encoding='utf-8') as stdout, (evidence / 'stderr.log').open('w', encoding='utf-8') as stderr:
            process = subprocess.Popen(command, cwd=exe.parent, env=env, stdout=stdout, stderr=stderr,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            report['desktop_pid'] = process.pid
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('Desktop exited before readiness')
                tracked = descendants(process_snapshot(env), process.pid)
                if any(row['Name'].lower() == 'msedgewebview2.exe' and '--type=renderer' in (row.get('CommandLine') or '') for row in tracked):
                    break
                time.sleep(.2)
            else:
                raise TimeoutError('No ordinary EXE renderer')
            report['webview_paths'] = verify_profile(tracked, paths, paths.runtime / 'webview')
            assert all('--remote-debugging' not in (row.get('CommandLine') or '') for row in tracked)
            assert not list((paths.runtime / 'webview').rglob('DevToolsActivePort'))
            report['startup_capture'] = capture_window(process.pid, evidence / 'normal-start.png')
            save('ready.json', {
                'desktop_pid': process.pid, 'command': command, 'target_base_url': args.base_url,
                'target_model': args.model, 'auth_mode': 'api_key', 'fake_gateway': False,
                'max_calls': 1, 'max_tokens': 256, 'retries': 0,
                'finish_path': str(evidence / 'finish.json'),
                'instruction': 'Native UI only. Save public settings, provide authorized credentials only in memory, explicitly click test once. Capture post-test cleared fields and actual outcome. No enterprise scenario or fallback in this runtime.',
            })
            print(json.dumps({'ready': str(evidence / 'ready.json'), 'desktop_pid': process.pid}), flush=True)
            deadline = time.monotonic() + args.timeout
            while not (evidence / 'finish.json').exists():
                if process.poll() is not None:
                    raise RuntimeError('Desktop exited before native handoff')
                if time.monotonic() >= deadline:
                    raise TimeoutError('Native handoff timeout')
                time.sleep(.2)
            claims = json.loads((evidence / 'finish.json').read_text(encoding='utf-8'))
            assert claims['observed'] and claims['test_clicked_once'] and claims['result_observed']
            report['native_verification'] = claims
            report['final_capture'] = capture_window(process.pid, evidence / 'normal-final.png')
            close_own_window(process.pid)
            process.wait(timeout=15)
        assert process.returncode == 0
        database = database_result(paths.runtime / 'negotiation-v2.db')
        report['database'] = database
        assert database['integrity_check'] == 'ok' and database['sessions'] == 0 and database['bindings'] == 0
        assert len(database['configs']) == len(database['attempts']) == len(database['operations']) == len(database['tests']) == 1
        config = database['configs'][0]
        attempt = database['attempts'][0]
        outcome = database['operations'][0]
        assert config['base_url'] == args.base_url and config['model'] == args.model
        assert config['auth_mode'] == 'api_key' and config['fake_gateway'] is False and config['max_calls'] == 1
        assert attempt['owner_kind'] == 'connection_test' and attempt['model'] == args.model and attempt['service'] == args.base_url
        assert attempt['max_retries'] == 0 and attempt['retry_index'] == 0 and attempt['retry_of'] is None and 1 <= attempt['max_tokens'] <= 256
        assert attempt['actual_input'] == [
            {'role': 'system', 'content': 'Return one JSON object only: {"action":"pass","reason":"connection test"}.'},
            {'role': 'user', 'content': 'Minimal connection test. No enterprise data is included.'},
        ]
        assert outcome == database['tests'][0]
        assert outcome['attempt_ids'] == [attempt['call_attempt_id']]
        assert outcome['connection_id'] == attempt['connection_id'] and outcome['connection_version'] == attempt['connection_version']
        assert outcome['credential_epoch'] == attempt['credential_epoch']
        report['outcome'] = outcome
        report['single_attempt_verified'] = True
        report['remote_service_tested'] = attempt.get('http_sent') is not False
        report['request_count'] = 1
        report['passed'] = (outcome['status'] == 'completed' and outcome['passed'] is True
                            and outcome.get('action') == 'pass' and outcome['remote_request_count'] == 1
                            and outcome.get('http_sent') is True and 200 <= outcome.get('http_status', 0) < 300
                            and attempt['result'] == 'success')
        report['status'] = 'passed' if report['passed'] else 'supplier_test_failed'
    except BaseException as error:
        report.update(status='failed', passed=False, error=redact(type(error).__name__ + ': ' + str(error)))
    finally:
        if process is not None and process.poll() is None:
            close_own_window(process.pid)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
                report.update(forced_termination=True, status='failed', passed=False)
        report['exit_code'] = process.returncode if process else None
        deadline = time.monotonic() + 12
        remaining = []
        while tracked:
            remaining = matching_processes(process_snapshot(env), tracked)
            if not remaining or time.monotonic() >= deadline:
                break
            time.sleep(.2)
        report['remaining_owned_pids'] = [row['ProcessId'] for row in remaining]
        report['artifact_unchanged'] = sha(exe) == report['artifact_sha256']
        if remaining or not report['artifact_unchanged']:
            report.update(status='failed', passed=False)
        report['finished_at'] = time.time()
        save('report.json', report)
        scan = scan_secrets(paths.runtime, evidence, scan_values)
        scan['method'] = 'streaming_exact_current_authorized_credentials_utf8_utf16_with_overlap'
        scan['coverage_limit'] = 'Exact provided values in persistent files only; not arbitrary secrets, process memory or screenshot OCR. Verified embedded runtime excluded; browser storage included.'
        report['secret_scan'] = scan
        report['secret_scan_passed'] = scan['passed']
        if not scan['passed']:
            report.update(status='credential_scan_failed', passed=False)
        save('report.json', report)
    print(json.dumps({'status': report['status'], 'passed': report['passed'], 'report': str(evidence / 'report.json')}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
