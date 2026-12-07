"""Execute G1 path/backup/recovery evidence without touching old EXE or source history."""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths
PATHS = RuntimePaths.create().activate()

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
import subprocess
import time
from uuid import uuid4

from scenario import preset
from session import SessionService
from storage_v2 import Store

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, data):
    PATHS.checked(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def read_sessions(path):
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True)) as conn:
        return {row[0]: {'config': json.loads(row[1]), 'state': json.loads(row[2]), 'status': row[3]}
                for row in conn.execute('SELECT id,config,state,status FROM v2_sessions ORDER BY id')}


def run_command(output, name, command, expected=0):
    path = PATHS.checked(output / (name + '.log'))
    started = time.monotonic()
    with path.open('w', encoding='utf-8') as log:
        result = subprocess.run(command, cwd=ROOT, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                stdout=log, stderr=subprocess.STDOUT, timeout=60)
    record = {'name': name, 'argv': [str(part) for part in command], 'exit_code': result.returncode,
              'expected_exit_code': expected, 'elapsed_seconds': time.monotonic() - started, 'log': str(path)}
    if result.returncode != expected:
        raise RuntimeError(f'{name}: exit {result.returncode}, see {path}')
    return record


def sqlite_fault_drill(output):
    path = output / 'wal-and-full.db'
    store = Store(path, PATHS)
    service = SessionService(store)
    try:
        store.conn.execute('PRAGMA wal_autocheckpoint=0')
        initial = service.create(preset(count=2))
        sid = initial['id']
        store.command(sid, {'type': 'start', 'command_id': 'start'})
        service.run_cycle(sid)
        before = store.get(sid)
        wal = Path(str(path) + '-wal')
        wal_size = wal.stat().st_size
        with closing(sqlite3.connect(path.as_uri() + '?immutable=1', uri=True)) as disk:
            tables = {row[0] for row in disk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            raw_main_count = disk.execute('SELECT count(*) FROM v2_sessions').fetchone()[0] if 'v2_sessions' in tables else 0
        assert raw_main_count == 0 and wal_size > 0
        backup = output / 'wal-consistent-backup.db'
        store.backup(backup)
        with closing(sqlite3.connect(backup.as_uri() + '?mode=ro', uri=True)) as saved:
            backed_state = json.loads(saved.execute('SELECT state FROM v2_sessions WHERE id=?', (sid,)).fetchone()[0])
        assert backed_state['cycle'] == 1
        points = store.series(sid, 'A', granularity='event')['points']
        store.conn.execute('CREATE TABLE injected_full_payload(data BLOB)')
        store.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        pages = store.conn.execute('PRAGMA page_count').fetchone()[0]
        store.conn.execute('PRAGMA max_page_count=' + str(pages + 64))
        reached = []

        def fault(stage, index):
            if stage == 'before_commit':
                reached.append(stage)
                store.conn.execute('INSERT INTO injected_full_payload VALUES(zeroblob(1048576))')

        store.fault = fault
        failure = None
        try:
            service.run_cycle(sid)
        except sqlite3.OperationalError as error:
            failure = {'code': getattr(error, 'sqlite_errorcode', None), 'name': getattr(error, 'sqlite_errorname', None), 'message': str(error)}
        finally:
            store.fault = None
            store.conn.execute('PRAGMA max_page_count=1073741823')
        assert failure and failure['code'] == sqlite3.SQLITE_FULL and reached == ['before_commit']
        after = store.get(sid)
        assert after['state'] == before['state']
        assert store.series(sid, 'A', granularity='event')['points'] == points
        retried = service.run_cycle(sid)
        assert retried['state']['cycle'] == 2 and retried['state']['trade_count'] == 2
        report = {'session_id': sid, 'database': str(path), 'wal_bytes_before_backup': wal_size,
                  'main_file_without_wal_sessions': raw_main_count, 'backup_committed_cycle': backed_state['cycle'],
                  'backup': str(backup), 'fault_method': 'PRAGMA max_page_count then INSERT zeroblob inside before_commit hook; physical disk untouched',
                  'failure': failure, 'fault_stage': reached, 'state_unchanged_on_failure': True, 'metric_samples_unchanged_on_failure': True,
                  'cycle_before': before['state']['cycle'], 'cycle_after_failure': after['state']['cycle'],
                  'cycle_after_retry': retried['state']['cycle'], 'trades_after_retry': retried['state']['trade_count'],
                  'before': before['metrics'], 'after_failure': after['metrics'], 'after_retry': retried['metrics']}
        write_json(output / 'wal-full-drill.json', report)
        return report
    finally:
        service.close()
        store.close()


def abrupt_writer(output):
    output = PATHS.checked(output)
    store = Store(output / 'notification-loss.db', PATHS)
    service = SessionService(store)
    snap = service.create(preset(count=2))
    sid = snap['id']
    store.command(sid, {'type': 'start', 'command_id': 'start'})
    committed = service.run_cycle(sid)
    write_json(output / 'committed-before-abrupt-exit.json', {'pid': os.getpid(), 'session_id': sid,
                                                            'state': committed['state'], 'metrics': committed['metrics'],
                                                            'last_seq': committed['last_seq']})
    # Deliberately skip service/store close and all frontend notification.
    os._exit(73)


def reopen_after_abrupt_exit(output):
    previous = json.loads((output / 'committed-before-abrupt-exit.json').read_text(encoding='utf-8'))
    sid = previous['session_id']
    store = Store(output / 'notification-loss.db', PATHS)
    service = SessionService(store)
    try:
        resumed = store.get(sid)
        assert resumed['status'] == 'interrupted' and resumed['metrics'] == previous['metrics']
        page = store.events(sid, after=0, limit=200)
        assert any(event['type'] == 'cycle_end' and event['cycle'] == 1 for event in page['events'])
        service.command(sid, {'type': 'step', 'command_id': 'recover-single-step'})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            after = store.get(sid)
            if after['status'] == 'paused':
                break
            time.sleep(.01)
        assert after['status'] == 'paused' and after['state']['cycle'] == 2
        report = {'session_id': sid, 'old_pid': previous['pid'], 'process_exit_code': 73,
                  'notification_sent': False, 'status_on_reopen': resumed['status'], 'metrics_identical': True,
                  'cycle_recovered': resumed['state']['cycle'], 'next_single_step_cycle': after['state']['cycle'],
                  'restored_generation': resumed['state']['generation'], 'events_recovered': len(page['events'])}
        write_json(output / 'notification-loss-recovery.json', report)
        return report
    finally:
        service.close()
        store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-db', type=Path, default=PATHS.workspace / 'data/g1-cli-m1/negotiation-v2.db')
    parser.add_argument('--abrupt-writer', type=Path)
    args = parser.parse_args()
    if args.abrupt_writer:
        abrupt_writer(args.abrupt_writer)
    source = PATHS.checked(args.source_db)
    if not source.is_file():
        raise FileNotFoundError(source)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = PATHS.directory(PATHS.workspace / '规划/执行记录/G1/recovery' / (stamp + '-' + uuid4().hex[:6]))
    report = {'timestamp_utc': stamp, 'output': str(output), 'source_db': str(source), 'commands': [], 'status': 'running'}
    legacy_exe = PATHS.workspace / 'QuotaNegotiation.exe'
    report['old_exe_sha256_before'] = sha(legacy_exe)
    report['source_sha256_before'] = sha(source)
    original_rows = read_sessions(source)
    report['original_session_ids'] = list(original_rows)
    try:
        report['commands'].append(run_command(output, 'paths-recovery-tests', [sys.executable, '-B', 'tools/run_tests.py', 'test_v2_paths_recovery.py']))
        sys.path.insert(0, str(ROOT / 'tests'))
        from test_v2_paths_recovery import junction_probe
        report['junction'] = junction_probe(PATHS, output / 'junction-probe')
        backup = output / 'source-consistent-backup.db'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src, closing(sqlite3.connect(backup)) as dst:
            assert src.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            src.backup(dst)
        backup_hash = sha(backup)
        restored = output / '恢复 副本/negotiation-v2.db'
        report['commands'].append(run_command(output, 'restore-cli', [sys.executable, '-B', 'tools/restore_backup.py', str(backup), str(restored)]))
        assert read_sessions(restored) == original_rows
        report['restored_original_rows_identical'] = True
        export = output / 'restored-new-run.json'
        report['commands'].append(run_command(output, 'run-after-restore-cli', [sys.executable, '-B', 'v2_cli.py', '--db', str(restored), '--agents', '2', '--cycles', '8', '--export', str(export)]))
        report['commands'].append(run_command(output, 'recompute-cli', [sys.executable, '-B', 'tools/recompute_export.py', str(export), '--report', str(output / 'restored-new-run-recomputed.json')]))
        current = read_sessions(restored)
        assert all(current[sid] == row for sid, row in original_rows.items())
        report['new_cli_session_ids'] = sorted(set(current) - set(original_rows))
        report['original_rows_preserved_after_new_run'] = True
        corrupt = output / 'corrupt-backup.db'
        corrupt.write_bytes(b'corrupt backup fixture, retained for diagnosis')
        restored_hash = sha(restored)
        report['commands'].append(run_command(output, 'refuse-overwrite-cli', [sys.executable, '-B', 'tools/restore_backup.py', str(corrupt), str(restored)], expected=1))
        assert sha(restored) == restored_hash
        refused = output / 'corrupt-restore-not-created.db'
        report['commands'].append(run_command(output, 'refuse-corrupt-cli', [sys.executable, '-B', 'tools/restore_backup.py', str(corrupt), str(refused)], expected=1))
        assert not refused.exists()
        report['corrupt_backup_did_not_overwrite_or_create_db'] = True
        report['wal_and_full'] = sqlite_fault_drill(output)
        report['commands'].append(run_command(output, 'abrupt-writer', [sys.executable, '-B', 'tools/recovery_drill.py', '--abrupt-writer', str(output)], expected=73))
        report['notification_loss'] = reopen_after_abrupt_exit(output)
        report['old_exe_sha256_after'] = sha(legacy_exe)
        report['source_sha256_after'] = sha(source)
        report['consistent_backup_sha256'] = sha(backup)
        assert report['old_exe_sha256_before'] == report['old_exe_sha256_after'] == '817c50fd96f16592c01d719a8612170eeb4a41ee8b1f40d6bf4c883a6796c19e'
        assert report['source_sha256_before'] == report['source_sha256_after']
        assert report['consistent_backup_sha256'] == backup_hash
        report.update(status='passed', restored_db=str(restored), source_and_old_exe_unchanged=True,
                      new_export=str(export), limitations=['No physical disk exhaustion was performed', 'Desktop upgrade/rendering is covered by separate evidence'])
        write_json(output / 'report.json', report)
        print(json.dumps({'status': report['status'], 'report': str(output / 'report.json'), 'restored_db': str(restored),
                          'original_session_ids': report['original_session_ids'], 'new_cli_session_ids': report['new_cli_session_ids']}, ensure_ascii=False), flush=True)
        return 0
    except BaseException as error:
        report.update(status='failed', error=f'{type(error).__name__}: {error}')
        write_json(output / 'report.json', report)
        raise


if __name__ == '__main__':
    raise SystemExit(main())
