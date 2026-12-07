"""Copy-only rc2/G1.2 recovery drill; never opens a user's existing DB writable.

Uses a synthetic historical fixture created by the frozen rc2 source, then only
copies. Every child uses -I -B -S and an explicit source path. No third-party
packages, desktop, service or remote requests are involved.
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

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT.parent


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def table_fingerprints(path):
    # Closed, checkpointed fixture copies only; immutable explicitly forbids
    # SQLite from creating side files while comparing these snapshots.
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        return {name: hashlib.sha256(json.dumps(db.execute('SELECT * FROM ' + name + ' ORDER BY rowid').fetchall(),
                                                ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'v2_%'")}


def create_fixture(store, config):
    from engine_v2 import advance
    from policies import agent_view
    from concession import rule_decide
    config['run'].update(cycle_limit=12, interval_ms=0)
    row = store.create(config)
    sid = row['id']
    store.command(sid, {'type': 'start', 'command_id': 'fixture-start'})
    state, memory = store.get(sid)['state'], {}
    for cycle in range(12):
        actions = {}
        for agent in config['agents']:
            aid = agent['id']
            actions[aid], memory[aid], _ = rule_decide(agent_view(config, state, aid), memory.get(aid))
        candidate, events = advance(config, state, actions)
        store.commit_cycle(sid, state, candidate, events, 'fixture-' + str(cycle))
        state = candidate
    final = store.get(sid)
    return {'session_id': sid, 'status': final['status'], 'model_version': config['model_version'],
            'resource_unit': config['resource']['unit'], 'money_unit': config['money']['unit'],
            'state': final['state'], 'metrics': final['metrics']}


def worker(args):
    sys.path.insert(0, str(Path(args.source_dir).resolve()))
    from runtime_paths import RuntimePaths
    paths = RuntimePaths.create(WORKSPACE, Path(args.db).parent / 'profile-runtime').activate()
    from storage_v2 import Store, Conflict
    from scenario import preset, normalize
    if args.worker == 'expect-refusal':
        try:
            store = Store(args.db, paths)
        except Conflict as exc:
            if 'database_newer_than_application' not in str(exc):
                raise
            print(json.dumps({'refused': True, 'reason': str(exc)}))
            return
        else:
            version = store.conn.execute('PRAGMA user_version').fetchone()[0]
            store.close()
            print(json.dumps({'refused': False, 'schema_version': version}))
            return
    with closing(Store(args.db, paths)) as store:
        if args.worker == 'create-legacy':
            config = preset('two_firm', 2)
            config['protocol_version'] = 'continuous_v2.1'
            for agent in config['agents']:
                agent['policy'] = {'kind': 'rule_concession'}
            result = create_fixture(store, normalize(config))
        elif args.worker == 'append-energy':
            result = create_fixture(store, preset('electricity', 2))
        else:
            result = {'sessions': [{'session_id': row['id'], 'model_version': row['config']['model_version'],
                                    'resource_unit': row['config']['resource']['unit'],
                                    'money_unit': row['config']['money']['unit'],
                                    'state': row['state'], 'metrics': row['metrics']} for row in store.list()]}
            if args.worker == 'inspect-new':
                from connections import ConnectionRegistry
                registry = ConnectionRegistry(store)
                result['connections'] = registry.list()
                result['secret_memory_empty'] = not registry.secrets
        result['schema_version'] = store.conn.execute('PRAGMA user_version').fetchone()[0]
    print(json.dumps(result, ensure_ascii=False))


def main(args):
    sys.path.insert(0, str(ROOT))
    from runtime_paths import RuntimePaths
    paths = RuntimePaths.create(WORKSPACE, WORKSPACE / 'data/g1.2-tests/recovery-runner').activate()
    out = paths.checked(args.output)
    if out.exists():
        raise FileExistsError('Use a new evidence directory; no prior evidence is overwritten')
    out.mkdir(parents=True)
    old = ROOT / 'dist/NegoAgent-v2.0-g1.1-rc2/source'
    old_exe = old.parent / 'NegoAgent-v2.0.exe'
    manifest = old.parent / 'build-manifest.json'
    report = {'status': 'running', 'method': 'synthetic_rc2_fixture_then_copies_only',
              'production_databases_opened': False, 'desktop_started': False,
              'rc2_exe_sha256': sha(old_exe), 'rc2_manifest_sha256': sha(manifest),
              'commands': [], 'checks': [], 'runtime_paths': str(paths.runtime),
              'tool_sha256': sha(__file__), 'source_hashes': {name: sha(ROOT / name) for name in
                  ('storage_v2.py', 'scenario.py', 'electricity.py', 'evaluation.py', 'runtime_paths.py')}}
    # Explicit file location avoids importing an unrelated installed package.
    import importlib.util
    spec = importlib.util.spec_from_file_location('g12_restore_tool', ROOT / 'tools/restore_backup.py')
    restore_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restore_module)

    def run(source, mode, database):
        command = [sys.executable, '-I', '-B', '-S', str(Path(__file__).resolve()), '--worker', mode,
                   '--source-dir', str(source), '--db', str(database)]
        result = subprocess.run(command, cwd=WORKSPACE, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                capture_output=True, text=True, encoding='utf-8')
        filename = str(len(report['commands']) + 1).zfill(2) + '-' + mode + '-' + database.stem + '.log'
        (out / filename).write_text(result.stdout + result.stderr, encoding='utf-8')
        report['commands'].append({'command': command, 'exit_code': result.returncode, 'log': filename})
        if result.returncode:
            raise RuntimeError(f'{mode} exited {result.returncode}; see {filename}')
        return json.loads(result.stdout)

    def check(name, condition, details=None):
        report['checks'].append({'name': name, 'passed': bool(condition), 'details': details})
        if not condition:
            raise AssertionError(name)

    try:
        check('rc2_identity', report['rc2_exe_sha256'] == '02fab4b76d6e6b3e6fbfbc128935a7a8d5941b3ed35aa11b13ab447545a9a7ce')
        baseline = out / 'rc2-original-fixture.db'
        legacy = run(old, 'create-legacy', baseline)
        before_hash, before_tables = sha(baseline), table_fingerprints(baseline)
        upgraded = out / 'g12-upgrade-copy.db'
        report['copy_legacy'] = restore_module.restore(baseline, upgraded, paths)
        first = run(ROOT, 'inspect-new', upgraded)
        second = run(ROOT, 'inspect-new', upgraded)
        check('legacy_read_after_two_opens', len(first['sessions']) == 1 and first == second)
        check('legacy_semantics_preserved', first['sessions'][0]['metrics'] == legacy['metrics'] and
              first['sessions'][0]['state'] == legacy['state'])
        check('legacy_v2_tables_unchanged', all(table_fingerprints(upgraded).get(name) == value for name, value in before_tables.items()))
        check('credentials_not_restored', first['secret_memory_empty'])
        paired_backup = out / 'before-electricity-backup.db'
        report['backup_before_energy'] = restore_module.restore(upgraded, paired_backup, paths)
        auto_before = set(out.glob('backup-before-energy-v4-*.db'))
        pre_energy_tables = table_fingerprints(upgraded)
        energy = run(ROOT, 'append-energy', upgraded)
        new_view = run(ROOT, 'inspect-new', upgraded)
        auto_after = set(out.glob('backup-before-energy-v4-*.db'))
        created_backups = auto_after - auto_before
        check('one_automatic_pre_energy_backup', len(created_backups) == 1)
        automatic_backup = next(iter(created_backups))
        with closing(sqlite3.connect(automatic_backup.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            automatic_schema = db.execute('PRAGMA user_version').fetchone()[0]
            automatic_integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
        check('automatic_backup_is_schema3_and_integral', automatic_schema == 3 and automatic_integrity == 'ok')
        check('automatic_backup_preserves_pre_energy_tables', table_fingerprints(automatic_backup) == pre_energy_tables)
        report['automatic_pre_energy_backup'] = {'path': str(automatic_backup), 'sha256': sha(automatic_backup),
                                                 'schema_version': automatic_schema, 'integrity_check': automatic_integrity}
        check('new_and_old_models_coexist', {x['model_version'] for x in new_view['sessions']} ==
              {'piecewise_v2', 'electricity_single_slot_v1'})
        check('energy_reopen_metrics_match', next(x for x in new_view['sessions'] if x['session_id'] == energy['session_id'])['metrics'] == energy['metrics'])
        rollback = out / 'rc2-paired-rollback-copy.db'
        report['restore_paired'] = restore_module.restore(paired_backup, rollback, paths)
        old_view = run(old, 'inspect-old', rollback)
        check('rc2_paired_restore_original_semantics', len(old_view['sessions']) == 1 and old_view['sessions'][0]['metrics'] == legacy['metrics'])
        dangerous = out / 'old-refusal-test-copy.db'
        restore_module.restore(upgraded, dangerous, paths)
        refusal = run(old, 'expect-refusal', dangerous)
        check('rc2_refuses_new_electricity_database', refusal['refused'], refusal)
        check('original_fixture_unchanged', sha(baseline) == before_hash)
        check('original_rc2_exe_unchanged', sha(old_exe) == report['rc2_exe_sha256'])
        check('tested_source_stable', all(sha(ROOT / name) == value for name, value in report['source_hashes'].items()))
        report.update(status='passed', legacy_session_id=legacy['session_id'], energy_session_id=energy['session_id'],
                      schemas={'legacy': legacy['schema_version'], 'new_energy': energy['schema_version'], 'rollback': old_view['schema_version']})
    except BaseException as exc:
        report.update(status='failed', error=f'{type(exc).__name__}: {exc}')
    finally:
        report['database_hashes'] = {p.name: sha(p) for p in out.glob('*.db')}
        write_json(out / 'report.json', report)
        print(json.dumps({'status': report['status'], 'report': str(out / 'report.json')}, ensure_ascii=False))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output')
    parser.add_argument('--worker', choices=('create-legacy', 'append-energy', 'inspect-new', 'inspect-old', 'expect-refusal'))
    parser.add_argument('--source-dir')
    parser.add_argument('--db')
    args = parser.parse_args()
    if args.worker:
        worker(args)
    else:
        if not args.output:
            parser.error('--output is required')
        raise SystemExit(main(args))
