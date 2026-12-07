"""Workspace boundaries, SQLite-full rollback, migration and restore protection."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from nego_v2.engine_v2 import advance
from nego_v2.runtime_paths import RuntimePaths, default_workspace, isolated_temp_dir
from nego_v2.scenario import preset
from nego_v2.session import SessionService
from nego_v2.storage_v2 import Store
from tools.restore_backup import restore


OLD_EXE_SHA256 = '817c50fd96f16592c01d719a8612170eeb4a41ee8b1f40d6bf4c883a6796c19e'


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def junction_probe(paths, folder):
    """Only create/remove the junction entry inside workspace; target stays read-only."""
    if os.name != 'nt':
        raise unittest.SkipTest('Windows junction test')
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        raise unittest.SkipTest('PowerShell unavailable for safe nonrecursive junction removal')
    folder = paths.directory(folder)
    link = folder / 'external-readonly-junction'
    target = Path(sys.executable).resolve().parent
    if not target.is_dir() or target.is_relative_to(paths.workspace):
        raise unittest.SkipTest('No existing external Python directory for read-only junction target')
    probe = 'nego-forbidden-probe-' + uuid4().hex + '.db'
    outside_probe = target / probe
    assert not outside_probe.exists()
    env = {**os.environ, 'NEGO_TEST_JUNCTION': str(link), 'NEGO_TEST_TARGET': str(target)}
    create = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command',
                             'New-Item -ItemType Junction -Path $env:NEGO_TEST_JUNCTION -Target $env:NEGO_TEST_TARGET -ErrorAction Stop | Out-Null'],
                            env=env, capture_output=True, text=True, timeout=15)
    if create.returncode != 0:
        raise unittest.SkipTest('junction creation unavailable: ' + create.stderr[-500:])
    try:
        assert link.is_junction() and link.resolve() == target
        for operation in (lambda: paths.checked(link / probe), lambda: paths.directory(link / probe), lambda: Store(link / probe, paths)):
            try:
                operation()
            except ValueError as error:
                assert 'write_outside_workspace' in str(error)
            else:
                raise AssertionError('junction escape was accepted')
        assert not outside_probe.exists()
        result = {'junction': str(link), 'target_read_only': str(target), 'resolved_outside_rejected': True,
                  'external_probe_created': False, 'cleanup': 'Remove-Item -LiteralPath without recursion'}
    finally:
        # Validate the entry path, not its external resolved target, before unlinking.
        assert link.parent.resolve().is_relative_to(paths.workspace) and link.is_junction()
        remove = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command',
                                 'Remove-Item -LiteralPath $env:NEGO_TEST_JUNCTION -Force -ErrorAction Stop'],
                                env=env, capture_output=True, text=True, timeout=15)
        if remove.returncode or link.exists():
            raise RuntimeError('junction cleanup failed; external target untouched: ' + remove.stderr[-500:])
    return result


class PathsRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.paths = RuntimePaths.create()
        self.folder = tempfile.TemporaryDirectory(prefix='paths-recovery-', dir=isolated_temp_dir())
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def store(self, name='source.db'):
        store = Store(self.root / name, self.paths)
        self.addCleanup(store.close)
        return store

    def test_external_paths_rejected_before_write(self):
        unauthorized = self.paths.workspace.parent / ('nego-outside-' + uuid4().hex)
        self.assertFalse(unauthorized.exists())
        for operation in (lambda: RuntimePaths.create(runtime=unauthorized),
                          lambda: RuntimePaths.create(runtime='../' + unauthorized.name),
                          lambda: self.paths.directory(unauthorized),
                          lambda: self.paths.directory('../' + unauthorized.name),
                          lambda: Store(unauthorized / 'data.db', self.paths)):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                operation()
        self.assertFalse(unauthorized.exists())
        self.assertEqual(self.paths.checked('nested/../.agent_tmp'), self.paths.workspace / '.agent_tmp')

    def test_workspace_defaults_and_explicit_override(self):
        alternative = self.root / '迁移 workspace'
        alternative.mkdir()
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(RuntimePaths.create().workspace, default_workspace())
            self.assertEqual(default_workspace(), Path(__file__).resolve().parent.parent)
            with patch.dict(os.environ, NEGO_WORKSPACE=str(alternative)):
                self.assertEqual(RuntimePaths.create().workspace, alternative)
                self.assertEqual(RuntimePaths.create(self.root).workspace, self.root)
        with patch.dict(os.environ, {}, clear=True), patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(alternative / 'NegoBackend-v2.exe')):
            self.assertEqual(RuntimePaths.create().workspace, alternative)
        self.assertFalse((alternative / 'data').exists())

    def test_selected_workspace_keeps_runtime_and_database_inside(self):
        alternative = self.root / 'relocated'
        alternative.mkdir()
        paths = RuntimePaths.create(alternative, 'data/custom')
        self.assertEqual(paths.runtime, alternative / 'data/custom')
        for target in (self.root / 'outside.db', '../outside.db'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                Store(target, paths)
        with self.assertRaises(ValueError):
            RuntimePaths.create(alternative, self.root / 'outside-runtime')
        self.assertFalse((self.root / 'outside.db').exists())
        self.assertFalse((self.root / 'outside-runtime').exists())

    def test_junction_escape_rejected_without_external_write(self):
        result = junction_probe(self.paths, self.root / 'junction-check')
        self.assertTrue(result['resolved_outside_rejected'])
        self.assertFalse(result['external_probe_created'])

    def test_legacy_executable_preserved_hash(self):
        executable = self.paths.workspace / 'QuotaNegotiation.exe'
        if not executable.exists():
            self.skipTest('Legacy executable is not distributed with the source checkout')
        self.assertTrue(executable.is_file())
        self.assertEqual(sha(executable), OLD_EXE_SHA256)

    def test_uncheckpointed_wal_backup_and_restore_to_new_database(self):
        source = self.store()
        source.conn.execute('PRAGMA wal_autocheckpoint=0')
        config = preset(count=2)
        first = source.create(config)
        source.command(first['id'], {'command_id': 'start', 'type': 'start'})
        candidate, events = advance(first['config'], first['state'], {})
        source.commit_cycle(first['id'], first['state'], candidate, events, 'attempt')
        wal = Path(str(source.path) + '-wal')
        self.assertTrue(wal.is_file() and wal.stat().st_size > 0)
        with closing(sqlite3.connect(source.path.as_uri() + '?immutable=1', uri=True)) as disk:
            tables = {row[0] for row in disk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            disk_count = disk.execute('SELECT count(*) FROM v2_sessions').fetchone()[0] if 'v2_sessions' in tables else 0
        self.assertEqual(disk_count, 0)  # current committed row exists only through WAL
        backup = self.root / 'consistent.db'
        source.backup(backup)
        checksum = sha(backup)
        destination = self.root / 'restored.db'
        report = restore(backup, destination, self.paths)
        self.assertEqual(report['integrity_check'], 'ok')
        self.assertEqual(report['sessions'], 1)
        recovered = self.store('restored.db')
        self.assertEqual(recovered.get(first['id'])['state']['cycle'], 1)
        self.assertEqual(recovered.get(first['id'])['status'], 'interrupted')
        self.assertEqual(sha(backup), checksum)
        with self.assertRaises(FileExistsError):
            restore(backup, destination, self.paths)

    def test_corrupt_backup_preserves_existing_files_and_no_new_database(self):
        invalid = self.root / 'corrupt.db'
        invalid.write_bytes(b'not a sqlite database; retain for diagnosis')
        original = sha(invalid)
        new = self.root / 'never-created.db'
        with self.assertRaises(sqlite3.DatabaseError):
            restore(invalid, new, self.paths)
        self.assertFalse(new.exists())
        self.assertEqual(sha(invalid), original)
        existing = self.root / 'existing.db'
        existing.write_bytes(b'unique-history')
        with self.assertRaises(FileExistsError):
            restore(invalid, existing, self.paths)
        self.assertEqual(existing.read_bytes(), b'unique-history')
        unauthorized = self.paths.workspace.parent / ('recovery-outside-' + uuid4().hex + '.db')
        with self.assertRaises(ValueError):
            restore(invalid, unauthorized, self.paths)
        self.assertFalse(unauthorized.exists())

    def test_sqlite_full_after_events_preserves_previous_atomic_boundary(self):
        store = self.store()
        service = SessionService(store)
        self.addCleanup(service.close)
        initial = service.create(preset(count=2))
        sid = initial['id']
        store.command(sid, {'type': 'start', 'command_id': 'start'})
        service.run_cycle(sid)
        before = store.get(sid)
        points = store.series(sid, 'A', granularity='event')['points']
        store.conn.execute('CREATE TABLE injected_full_payload(data BLOB)')
        store.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        page_count = store.conn.execute('PRAGMA page_count').fetchone()[0]
        # Leave enough space for requests and candidate events, then exhaust capacity
        # specifically after those rows have been inserted inside the cycle transaction.
        store.conn.execute('PRAGMA max_page_count=' + str(page_count + 64))
        reached = []

        def fault(stage, index):
            if stage == 'before_commit':
                reached.append(stage)
                store.conn.execute('INSERT INTO injected_full_payload VALUES(zeroblob(1048576))')

        store.fault = fault
        with self.assertRaises(sqlite3.OperationalError) as caught:
            service.run_cycle(sid)
        store.fault = None
        store.conn.execute('PRAGMA max_page_count=1073741823')
        self.assertEqual(getattr(caught.exception, 'sqlite_errorcode', None), sqlite3.SQLITE_FULL)
        self.assertEqual(reached, ['before_commit'])
        self.assertEqual(store.get(sid)['state'], before['state'])
        self.assertEqual(store.series(sid, 'A', granularity='event')['points'], points)
        self.assertEqual(store.conn.execute('SELECT count(*) FROM injected_full_payload').fetchone()[0], 0)
        result = service.run_cycle(sid)
        self.assertEqual(result['state']['cycle'], before['state']['cycle'] + 1)

    def test_committed_but_notification_lost_reopens_same_metrics(self):
        store = self.store()
        initial = store.create(preset(count=2))
        sid = initial['id']
        store.command(sid, {'type': 'start', 'command_id': 'start'})
        candidate, events = advance(initial['config'], initial['state'], {})
        store.commit_cycle(sid, initial['state'], candidate, events, 'commit-without-notify')
        committed = store.get(sid)
        store.close()  # No subscriber was notified; persistence is authoritative.
        reopened = self.store()
        restored = reopened.get(sid)
        self.assertEqual(restored['status'], 'interrupted')
        self.assertEqual(restored['state']['cycle'], 1)
        self.assertEqual(restored['metrics'], committed['metrics'])
        page = reopened.events(sid, after=1)
        self.assertTrue(any(event['type'] == 'cycle_end' for event in page['events']))
        self.assertEqual(len({event['event_id'] for event in page['events']}), len(page['events']))

    def test_migration_is_repeatable_and_original_legacy_data_is_preserved(self):
        path = self.root / 'legacy.db'
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute('CREATE TABLE runs(id INTEGER PRIMARY KEY,metadata TEXT)')
            conn.execute('INSERT INTO runs VALUES(7,?)', ('{"comp":0.5,"protocol":"legacy_v1"}',))
        store = self.store('legacy.db')
        backup, = self.root.glob('backup-before-v3-*.db')
        original_backup = sha(backup)
        with closing(sqlite3.connect(backup.as_uri()+'?mode=ro',uri=True)) as saved:
            self.assertEqual(saved.execute('SELECT metadata FROM runs WHERE id=7').fetchone()[0], '{"comp":0.5,"protocol":"legacy_v1"}')
            self.assertEqual(saved.execute('PRAGMA user_version').fetchone()[0], 0)
            self.assertEqual(saved.execute("SELECT count(*) FROM sqlite_master WHERE name='v2_sessions'").fetchone()[0], 0)
        metadata = store.conn.execute('SELECT metadata FROM runs WHERE id=7').fetchone()[0]
        store.close()
        store = self.store('legacy.db')
        self.assertEqual(store.conn.execute('SELECT metadata FROM runs WHERE id=7').fetchone()[0], metadata)
        self.assertEqual(list(self.root.glob('backup-before-v3-*.db')), [backup])
        self.assertEqual(sha(backup), original_backup)


if __name__ == '__main__':
    unittest.main()
