"""Bind preserved native acceptance, independent exports and interrupted restart."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from runtime_paths import RuntimePaths
import ui_g12_production as production
from ui_g12_connections import scan_secrets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime='data/g1.2-rc1-resume06/production').activate()
    output = paths.checked(args.report)
    if output.exists():
        raise FileExistsError('Preserve previous evidence: ' + str(output))
    batch = paths.workspace / '规划/执行记录/G1.2/20261206-upgrade'
    prior = batch / 'resume-06/production'
    recovery = batch / 'resume-07/production'
    independent = batch / 'resume-07/independent'
    sources = {
        'first': prior / 'first/report.json',
        'finish': prior / 'first/finish.json',
        'native_actions': prior / 'first/native-actions.json',
        'native_observations': prior / 'first/native-observations.txt',
        'final_screenshot': prior / 'first/normal-final.png',
        'prior_summary': prior / 'production-desktop-report.json',
        'prior_restart_failure': prior / 'restart/report.json',
        'first_fixture_requests': prior / 'fixture-requests.json',
        'recovery_report': recovery / 'production-recovery-report.json',
        'restart_failure': recovery / 'restart/report.json',
        'input_blocker': recovery / 'restart/input-blocker.json',
        'restart_accessibility': recovery / 'restart/native-restart-state.txt',
        'independent_exports': independent / 'production-exports-review.json',
        'independent_script': independent / 'review_production_exports.py',
        'resume_tool': ROOT / 'tools/resume_g12_production.py',
        'record_tool': Path(__file__).resolve(),
    }
    identities = {name: {'path': path.relative_to(paths.workspace).as_posix(),
                         'sha256': production.sha(path)} for name, path in sources.items()}
    read = lambda name: json.loads(sources[name].read_text(encoding='utf-8'))
    first = read('first')
    failed = read('restart_failure')
    exports = read('independent_exports')
    original = read('prior_summary')
    assert first == original['first'] and original['passed'] is False
    assert first['status'] == 'passed'
    assert first['verification'] == read('finish')
    assert failed['status'] == 'failed' and failed['exit_code'] == 0
    assert failed['remaining_owned_pids'] == [] and failed['artifact_unchanged'] is True
    assert exports['status'] == 'PASS' and exports['failed_assertions'] == 0
    assert exports['first_report_sha256'] == identities['first']['sha256']
    assert exports['source_script_sha256'] == identities['independent_script']['sha256']
    assert read('recovery_report')['tool_sha256'] == identities['resume_tool']['sha256']
    exe = paths.workspace / 'source-review/dist/NegoAgent-v2.0-g1.2-rc1/NegoAgent-v2.0.exe'
    manifest = exe.parent / 'build-manifest.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    assert production.sha(exe) == first['artifact_sha256'] == meta['artifacts'][exe.name]
    assert production.sha(manifest) == first['build_manifest_sha256']
    assert meta['runtime_sha256'] == first['runtime_sha256']
    imported_names = (
        'tools/ui_g12_production.py', 'tools/ui_g12_connections.py', 'tools/ui_desktop_probe.py',
        'tools/window_capture_probe.py', 'tools/recompute_energy_export.py', 'runtime_paths.py',
        'tools/audit_g12_release.py')
    frozen = json.loads((exe.parent / 'source/source-manifest.json').read_text(encoding='utf-8'))['files']
    imported_hashes = {name: production.sha(ROOT / name) for name in imported_names}
    assert all(value == frozen[name] for name, value in imported_hashes.items())
    assert production.sha(ROOT / 'tools/ui_g12_production.py') == original['tool_sha256']
    requests = read('first_fixture_requests')
    assert len(requests) == 1 and requests[0]['key_matches'] and requests[0]['max_tokens'] <= 256
    assert first['request_delta'] == 1 and first['exit_code'] == 0
    assert first['remaining_owned_pids'] == [] and first['artifact_unchanged'] is True
    for exported in first['exports']:
        for kind in ('json', 'csv', 'html'):
            assert production.sha(paths.checked(exported[kind])) == exported[kind + '_sha256']
    database_after = production.database_summary(paths.runtime / 'negotiation-v2.db')
    assert database_after == first['database']
    paths.directory(output.parent)
    report = {
        'format': 'nego_g12_native_first_evidence_v1', 'date': '2026-12-07 Asia/Hong_Kong',
        'method': 'preserved completed native first launch with independent historical action review',
        'sources': identities, 'imported_source_hashes': imported_hashes,
        'first': first, 'native_input': read('native_actions'),
        'independent_exports': exports, 'restart_failure': failed,
        'restart_blocker': read('input_blocker'), 'restart_completed': False,
        'database_after_failed_restart': database_after, 'persistent_state_preserved': True,
        'remote_service_tested': False, 'remote_status': 'blocked_missing_current_authorized_credential',
        'prior_evidence_preserved': False, 'secret_scan_passed': False,
        'action_provenance': {
            'thread_id': '01a24bd5-a1fd-7cb2-87e3-43fbac3253cb',
            'turn_id': '01a24bd5-a2cd-70a0-aef1-de966e789e9e',
            'drag_call_id': 'call_6762c7e50a4d406fb7a5f68bb0657113',
            'drag_observation_call_id': 'call_75ec36f9a1b84bf5a721d8eaa5f5649e',
            'tab_call_id': 'call_aafd7697625d4c5aa65c9766a1521c0f',
            'return_call_id': 'call_NvzeU3ukbfSV9hkijQaiqduH',
            'failed_initial_return_call_id': 'call_d2d0d004348e454981e81057c856b8ff',
            'reviewed_from': 'independent read_thread tool-call history and normal-final.png',
            'reviewer': 'gate_review',
            'initial_return_failure_not_counted': True,
            'native_actions': identities['native_actions'],
            'final_screenshot': identities['final_screenshot'],
        },
        'limitations': [
            'This report does not pass D01: the original restart timed out and the recovery desktop rejected native activation.',
            'Export event 80 is a cycle-7 trade cursor with six completed cycle boundaries, not the cycle-12 final state.',
            'Historical native drag and keyboard completion are distinct from the failed current restart.',
            'Exact public synthetic canary scan covers persistent files, not process memory or OCR of screenshots.',
            'Loopback fixtures and synthetic enterprise data do not constitute authorized remote smoke or real enterprise outcomes.',
        ],
    }
    production.save(output, report)
    with TemporaryDirectory(prefix='g12-scan-', dir=paths.workspace / '.agent_tmp') as empty:
        checked_empty = paths.checked(empty)
        assert checked_empty.parent == (paths.workspace / '.agent_tmp').resolve()
        report['secret_scan'] = {
            'runtime_and_prior_evidence': scan_secrets(
                paths.runtime, prior, (production.PUBLIC_SYNTHETIC_KEY,)),
            'continuation_evidence': scan_secrets(
                batch / 'resume-07', checked_empty, (production.PUBLIC_SYNTHETIC_KEY,)),
        }
    report['secret_scan_passed'] = all(value['passed'] for value in report['secret_scan'].values())
    report['prior_evidence_preserved'] = all(
        production.sha(sources[name]) == value['sha256'] for name, value in identities.items())
    assert report['prior_evidence_preserved']
    production.save(output, report)
    print(json.dumps({'report': str(output), 'sha256': production.sha(output),
                      'secret_scan_passed': report['secret_scan_passed'],
                      'scan_files': sum(value['files_checked'] for value in report['secret_scan'].values()),
                      'scan_bytes': sum(value['bytes_checked'] for value in report['secret_scan'].values()),
                      'restart_completed': False}, ensure_ascii=False))
    return 0 if report['secret_scan_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
