"""Resume only the interrupted ordinary-EXE restart, preserving prior evidence."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from runtime_paths import RuntimePaths
import ui_g12_production as production
from ui_g12_connections import gateway, scan_secrets


def identity(path, workspace):
    return {'path': path.relative_to(workspace).as_posix(), 'sha256': production.sha(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('exe', 'runtime-root', 'prior-evidence', 'evidence-dir'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime=args.runtime_root).activate()
    exe = paths.checked(args.exe)
    prior = paths.checked(args.prior_evidence)
    evidence = paths.checked(args.evidence_dir)
    assert exe.name == 'NegoAgent-v2.0.exe'
    if evidence.exists():
        raise FileExistsError('Preserve prior recovery evidence: ' + str(evidence))
    source_paths = {
        'prior_summary': prior / 'production-desktop-report.json',
        'first_report': prior / 'first/report.json',
        'first_finish': prior / 'first/finish.json',
        'native_actions': prior / 'first/native-actions.json',
        'native_observations': prior / 'first/native-observations.txt',
        'failed_restart': prior / 'restart/report.json',
        'fixture_requests': prior / 'fixture-requests.json',
    }
    sources = {name: identity(path, paths.workspace) for name, path in source_paths.items()}
    read = lambda name: json.loads(source_paths[name].read_text(encoding='utf-8'))
    first = read('first_report')
    prior_summary = read('prior_summary')
    requests = read('fixture_requests')
    native = read('native_actions')
    manifest = exe.parent / 'build-manifest.json'
    meta = json.loads(manifest.read_text(encoding='utf-8'))
    source_manifest = exe.parent / 'source/source-manifest.json'
    frozen = json.loads(source_manifest.read_text(encoding='utf-8'))['files']
    imported_names = (
        'tools/ui_g12_production.py', 'tools/ui_g12_connections.py', 'tools/ui_desktop_probe.py',
        'tools/window_capture_probe.py', 'tools/recompute_energy_export.py', 'runtime_paths.py')
    imported_hashes = {name: production.sha(ROOT / name) for name in imported_names}
    assert all(value == frozen[name] for name, value in imported_hashes.items())
    assert prior_summary['passed'] is False
    assert prior_summary['tool_sha256'] == production.sha(production.__file__)
    assert prior_summary['first'] == first
    assert read('failed_restart')['status'] == 'failed'
    assert first['status'] == 'passed' and first['phase'] == 'first'
    assert first['artifact_sha256'] == production.sha(exe) == meta['artifacts'][exe.name]
    assert first['build_manifest_sha256'] == production.sha(manifest)
    assert first['runtime_sha256'] == meta['runtime_sha256']
    assert first['exit_code'] == 0 and first['remaining_owned_pids'] == []
    assert first['artifact_unchanged'] and first['request_delta'] == 1
    assert first['verification'] == read('first_finish')
    assert all(first['verification'][name] is True for name in (
        'verified', 'connection_test_success_observed', 'energy_created_via_ui',
        'run_completed_observed', 'trade_replay_observed', 'json_csv_html_exported_via_ui'))
    assert native['U01_pointer_drag']['input'] == 'sky.drag'
    assert native['U06_physical_keyboard']['keys'] == ['Tab', 'Return']
    assert len(requests) == 1 and all(
        row['key_matches'] and row['max_tokens'] <= 256 and row['path'] == '/v1/chat/completions'
        and row['model'] == 'g12-real-type-fixture' for row in requests)
    for exported in first['exports']:
        for kind in ('json', 'csv', 'html'):
            assert production.sha(paths.checked(exported[kind])) == exported[kind + '_sha256']
    database = paths.runtime / 'negotiation-v2.db'
    before = production.database_summary(database)
    assert before == first['database'], 'Interrupted restart changed persistent state or attempts'
    evidence.mkdir(parents=True)
    report = {
        'format': 'nego_g12_production_recovery_v1',
        'method': 'preserved first launch plus resumed native ordinary EXE restart in same runtime',
        'public_synthetic_canary': True, 'remote_service_tested': False, 'passed': False,
        'tool_sha256': production.sha(__file__),
        'production_tool_sha256': production.sha(production.__file__),
        'secret_scan_tool_sha256': production.sha(ROOT / 'tools/ui_g12_connections.py'),
        'source_manifest_sha256': production.sha(source_manifest),
        'imported_source_hashes': imported_hashes,
        'sources': sources, 'first': first, 'native_input': native,
        'first_request_count': len(requests), 'database_before': before,
        'database_before_sha256': production.sha(database),
        'prior_failure_preserved': False, 'state_preserved': False,
    }
    output = evidence / 'production-recovery-report.json'
    production.save(output, report)
    try:
        with gateway() as (control, url):
            control.key = production.PUBLIC_SYNTHETIC_KEY
            report['restart'] = production.launch(
                exe, paths, evidence / 'restart', control, url, 'restart',
                expected_sessions=first['database']['sessions'], timeout=args.timeout)
            report['restart_request_count'] = len(control.snapshot())
            production.save(evidence / 'restart-fixture-requests.json', control.snapshot())
            assert report['restart_request_count'] == 0
        report['database_after'] = production.database_summary(database)
        report['database_after_sha256'] = production.sha(database)
        report['state_preserved'] = report['database_after'] == before
        report['exports'] = production.validate_exports(paths, first['verification'])
        assert report['exports'] == first['exports']
        report['prior_failure_preserved'] = all(
            production.sha(source_paths[name]) == value['sha256'] for name, value in sources.items())
        assert report['state_preserved'] and report['prior_failure_preserved']
        production.save(output, report)
        report['secret_scan'] = {
            'runtime_and_prior_evidence': scan_secrets(
                paths.runtime, prior, (production.PUBLIC_SYNTHETIC_KEY,)),
            'recovery_evidence': scan_secrets(
                evidence, evidence / 'restart', (production.PUBLIC_SYNTHETIC_KEY,)),
        }
        report['secret_scan_passed'] = all(value['passed'] for value in report['secret_scan'].values())
        report['passed'] = report['secret_scan_passed']
    except BaseException as error:
        report['error'] = type(error).__name__ + ': ' + str(error)
        raise
    finally:
        production.save(output, report)
    print(json.dumps({'passed': report['passed'], 'report': str(output)}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
