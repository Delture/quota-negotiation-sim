"""Copy-only G1.1 packaged desktop recovery audit; never opens a visible GUI.

The check EXE executes the production shell's smoke path. Every application
process receives workspace paths before startup; all fault injection affects
new copies. This is backend/recovery evidence, not normal UI acceptance.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths
from restore_backup import restore
from desktop_recovery_drill import pid_gone


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def rows(path):
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True)) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        result = {name: db.execute('SELECT * FROM "' + name + '" ORDER BY rowid').fetchall()
                  for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'v2_%'")}
        return db.execute('PRAGMA user_version').fetchone()[0], result


class Audit:
    def __init__(self, args):
        self.paths = RuntimePaths.create(runtime=args.runtime_root).activate()
        self.out = self.paths.checked(args.evidence_dir)
        if self.out.exists():
            raise FileExistsError('Use a new evidence directory')
        self.paths.directory(self.out)
        self.release = self.paths.checked(args.release)
        self.old = self.paths.checked(args.old_release)
        self.source = self.paths.checked(args.source_db)
        self.meta = json.loads((self.release / 'build-manifest.json').read_text(encoding='utf-8'))
        self.env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NEGO_ENABLE_LIVE_TESTS='0')
        self.steps = []
        self.opener = build_opener(ProxyHandler({}))

    def save(self, name, value):
        path = self.paths.checked(self.out / name)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def note(self, name, **value):
        self.steps.append({'name': name, 'timestamp': time.time(), **value})
        self.save('steps.json', self.steps)
        print(name, flush=True)

    def smoke(self, label, runtime, release=None, exe=None, port=0, expected_error=None):
        release = release or self.release
        exe = exe or release / 'NegoAgent-v2.0-check.exe'
        command = [str(exe), '--smoke-test', '--workspace', str(self.paths.workspace),
                   '--runtime-root', str(runtime), '--port', str(port)]
        started = time.perf_counter()
        completed = subprocess.run(command, cwd=exe.parent, env=self.env, capture_output=True,
                                   text=True, encoding='utf-8', timeout=90,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        (self.out / (label + '-stdout.log')).write_text(completed.stdout, encoding='utf-8')
        (self.out / (label + '-stderr.log')).write_text(completed.stderr, encoding='utf-8')
        report = json.loads(completed.stdout)
        report.update(command=command, exit_code=completed.returncode, elapsed_s=time.perf_counter()-started,
                      artifact_sha256=sha(exe))
        self.save(label + '.json', report)
        if expected_error is not None:
            assert completed.returncode != 0 and expected_error in report.get('error', ''), report
        else:
            assert completed.returncode == 0 and report['home_status'] == 200 and report['backend_reaped'], report
            assert pid_gone(report['backend_pid']), report
            unpacked = self.paths.checked(report['runtime_dir'])
            manifest = json.loads((unpacked / 'runtime-manifest.json').read_text(encoding='utf-8'))
            assert all(sha(unpacked / name) == digest for name, digest in manifest['files'].items())
        self.note(label, result=report)
        return report

    @contextmanager
    def backend(self, unpacked, runtime, label):
        control = self.paths.directory(self.out / (label + '-control'))
        port_file, token_file = control / 'port', control / 'token'
        exe = Path(unpacked) / 'NegoBackend-v2.exe'
        command = [str(exe), '--workspace', str(self.paths.workspace), '--runtime-root', str(runtime),
                   '--no-browser', '--port', '0', '--port-file', str(port_file), '--token-file', str(token_file)]
        with (self.out / (label + '-stdout.log')).open('w', encoding='utf-8') as out, (self.out / (label + '-stderr.log')).open('w', encoding='utf-8') as err:
            process = subprocess.Popen(command, cwd=exe.parent, env=self.env, stdout=out, stderr=err,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline = time.monotonic()+30
                while not (port_file.exists() and token_file.exists()):
                    if process.poll() is not None:
                        raise RuntimeError('packaged backend exited ' + str(process.returncode))
                    if time.monotonic() > deadline:
                        raise TimeoutError('packaged backend handshake')
                    time.sleep(.05)
                base = 'http://127.0.0.1:' + port_file.read_text()
                token = token_file.read_text()
                def request(path, body=None):
                    req = Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                  headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json', 'Origin': base})
                    with self.opener.open(req, timeout=30) as response:
                        return json.load(response)
                yield request, process
            finally:
                if port_file.exists():
                    port_file.unlink()
                if process.poll() is None:
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=10)
                        raise RuntimeError('graceful packaged backend shutdown failed')
                if token_file.exists():
                    token_file.unlink()
                assert pid_gone(process.pid)
                self.note(label + '-reaped', pid=process.pid, exit_code=process.returncode, command=command)

    def run(self):
        immutable = {str(path): sha(path) for folder in (self.release, self.old) for path in folder.glob('*.exe')}
        immutable[str(self.source)] = sha(self.source)
        immutable[str(self.paths.workspace / 'QuotaNegotiation.exe')] = sha(self.paths.workspace / 'QuotaNegotiation.exe')
        backup = self.out / 'g1-consistent-schema2.db'
        restore(self.source, backup, self.paths)
        schema, original = rows(backup)
        assert schema == 2
        old_root = self.paths.directory(self.paths.runtime / 'old-paired-copy')
        new_root = self.paths.directory(self.paths.runtime / 'new-migrated-copy')
        restore(backup, old_root / 'negotiation-v2.db', self.paths)
        restore(backup, new_root / 'negotiation-v2.db', self.paths)
        self.smoke('01-old-paired-schema2', old_root, release=self.old)
        old_schema, old_rows = rows(old_root / 'negotiation-v2.db')
        assert old_schema == 2 and all(old_rows[name] == value for name, value in original.items())
        first = self.smoke('02-new-migration', new_root)
        new_schema, new_rows = rows(new_root / 'negotiation-v2.db')
        assert new_schema == 3 and all(new_rows[name] == value for name, value in original.items())
        self.smoke('03-new-repeat-open', new_root)
        assert len(list(new_root.glob('backup-before-v3-*.db'))) == 1
        # Old shell refuses a separate schema3 copy; neither the new working DB nor
        # the original schema2 source is opened by old software.
        refusal_root = self.paths.directory(self.paths.runtime / 'old-refuses-new-copy')
        restore(new_root / 'negotiation-v2.db', refusal_root / 'negotiation-v2.db', self.paths)
        self.smoke('04-old-refuses-schema3', refusal_root, release=self.old, expected_error='退出')
        old_meta=json.loads((self.old/'build-manifest.json').read_text(encoding='utf-8'))
        old_backend=refusal_root/'runtime'/old_meta['runtime_sha256'][:12]/'NegoBackend-v2.exe'
        refused=subprocess.run([str(old_backend),'--workspace',str(self.paths.workspace),
                                '--runtime-root',str(refusal_root),'--no-browser','--port','0'],
                               cwd=old_backend.parent,env=self.env,capture_output=True,text=True,
                               encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        (self.out/'04-old-refuses-schema3-backend.log').write_text(refused.stdout+refused.stderr,encoding='utf-8')
        assert refused.returncode!=0 and 'database_newer_than_application' in refused.stderr
        self.smoke('05-rollback-old-paired-schema2', old_root, release=self.old)
        assert all(rows(old_root / 'negotiation-v2.db')[1][name] == value for name, value in original.items())
        self.note('migration-and-paired-rollback', original_session_ids=[row[0] for row in original['v2_sessions']],
                  original_tables_unchanged=True, repeat_migration_backup_count=1)

        unpacked = Path(first['runtime_dir'])
        # Real packaged-backend process is killed after several complete cycles.
        # The committed database is read only after the process has exited.
        with self.backend(unpacked, new_root, '06-interrupt-running-backend') as (request, process):
            config = request('/api/v2/presets?name=synthetic&count=2')
            config.pop('request_id', None)
            config['name'] = 'G1.1 打包后端中断恢复核验'
            config['run'].update(cycle_limit=1000, interval_ms=250)
            config['protocol_version'] = 'continuous_v2.1'
            for agent in config['agents']:
                agent['policy'] = {'kind': 'rule_concession'}
            snap = request('/api/v2/sessions', {'config': config, 'request_id': uuid4().hex})
            sid = snap['id']
            request('/api/v2/sessions/'+sid+'/commands', {'type': 'start', 'command_id': uuid4().hex,
                                                        'expected_version': snap['state']['state_version']})
            deadline = time.monotonic()+30
            while time.monotonic()<deadline:
                snap = request('/api/v2/sessions/'+sid)
                if snap['state']['cycle'] >= 3:
                    break
                time.sleep(.05)
            assert snap['state']['cycle'] >= 3 and snap['status'] == 'running'
            process.kill(); process.wait(timeout=10)
        db = new_root / 'negotiation-v2.db'
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True)) as conn:
            committed = json.loads(conn.execute('SELECT state FROM v2_sessions WHERE id=?', (sid,)).fetchone()[0])
            events_before = [row[0] for row in conn.execute('SELECT data FROM v2_events WHERE session_id=? ORDER BY seq', (sid,))]
        self.save('committed-after-process-kill.json', {'session_id': sid, 'state': committed, 'events': events_before})
        with self.backend(unpacked, new_root, '07-reopen-and-single-step') as (request, _):
            snap = request('/api/v2/sessions/'+sid)
            assert snap['status'] == 'interrupted' and snap['state']['cycle'] == committed['cycle'], snap
            assert snap['state']['generation']==committed['generation']+1
            assert {k:v for k,v in snap['state'].items() if k!='generation'} == {k:v for k,v in committed.items() if k!='generation'}
            before = request('/api/v2/sessions/'+sid+'/export?format=json')
            assert before['events'][:len(events_before)]==[json.loads(value) for value in events_before]
            self.save('recovered-run-before-step.json', before)
            request('/api/v2/sessions/'+sid+'/commands', {'type': 'step', 'command_id': uuid4().hex,
                                                        'expected_version': snap['state']['state_version']})
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                stepped=request('/api/v2/sessions/'+sid)
                if stepped['status']=='paused' and stepped['state']['cycle']==committed['cycle']+1:
                    break
                time.sleep(.05)
            assert stepped['status']=='paused' and stepped['state']['cycle']==committed['cycle']+1, stepped
            self.save('recovered-run-after-step.json', request('/api/v2/sessions/'+sid+'/export?format=json'))
        self.note('committed-boundary-recovery', session_id=sid, interrupted_cycle=committed['cycle'],
                  stepped_cycle=stepped['state']['cycle'], original_events_retained=True)

        stable_rows=rows(db)[1]
        js=unpacked/'web/v2.js'; original_js=js.read_bytes()
        js.write_bytes(original_js+b'\n// isolated deliberate corruption\n')
        self.smoke('08-repair-runtime-file', new_root)
        assert js.read_bytes()==original_js and rows(db)[1]==stable_rows
        js.write_bytes(original_js+b'\n// isolated deliberate manifest corruption\n')
        manifest_file=unpacked/'runtime-manifest.json'
        mutable=json.loads(manifest_file.read_text(encoding='utf-8'))
        mutable['files']['web/v2.js']=sha(js)
        manifest_file.write_text(json.dumps(mutable),encoding='utf-8')
        self.smoke('09-repair-runtime-and-manifest', new_root)
        assert js.read_bytes()==original_js and rows(db)[1]==stable_rows
        self.note('runtime-corruption-repaired', quarantines=[str(p) for p in unpacked.parent.glob('.corrupt-*')], data_unchanged=True)

        incomplete_root=self.paths.directory(self.paths.runtime/'partial-unpack-copy')
        incomplete=self.paths.directory(incomplete_root/'runtime'/self.meta['runtime_sha256'][:12])
        (incomplete/'NegoBackend-v2.exe').write_bytes(b'partial extraction fixture; not executable')
        recovered=self.smoke('10-partial-extraction-recovery', incomplete_root)
        assert recovered['cache_hit'] is False and list(incomplete.parent.glob('.corrupt-*'))
        self.note('partial-extraction-method', method='incomplete target directory without completion marker; deterministic fault fixture, not OS-kill timing')

        archive=Path(self.meta['runtime_archive']['path'])
        payload=archive.read_bytes(); image=(self.release/'NegoAgent-v2.0-check.exe').read_bytes()
        offset=image.find(payload); assert offset>=0
        damaged=bytearray(payload);damaged[len(damaged)//2]^=1
        bad=self.out/'NegoAgent-corrupted-copy-check.exe'
        bad.write_bytes(image[:offset]+damaged+image[offset+len(payload):])
        self.smoke('11-corrupt-embedded-runtime-rejected', new_root, exe=bad, expected_error='SHA-256')
        assert rows(db)[1]==stable_rows
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1',0));occupied.listen()
            self.smoke('12-port-conflict-rejected', new_root, port=occupied.getsockname()[1], expected_error='退出')
        self.smoke('13-after-fault-normal-production-exe', new_root, exe=self.release/'NegoAgent-v2.0.exe')
        assert rows(db)[1]==stable_rows
        assert all(sha(path)==digest for path,digest in immutable.items())
        report={'status':'passed','release':str(self.release),'build_manifest_sha256':sha(self.release/'build-manifest.json'),
                'verification_script_sha256':sha(__file__),
                'runtime_sha256':self.meta['runtime_sha256'],'source_manifest_sha256':self.meta['source_manifest_sha256'],
                'session_id':sid,'runtime_root':str(self.paths.runtime),'preserved_files':immutable,
                'original_and_release_hashes_unchanged':True,'old_schema2_pair_works':True,
                'old_exe_rejects_schema3':True,'migration_repeated_without_duplicate_import':True,
                'runtime_corruption_and_manifest_recovered':True,'partial_extraction_recovered':True,
                'corrupt_embedded_archive_rejected':True,'port_conflict_rejected':True,
                'normal_production_smoke_passed':True,'all_owned_processes_reaped':True,
                'limitations':['No visible GUI was opened; normal UI flows are separate evidence.',
                               'Partial extraction uses a deterministic incomplete-directory fixture.',
                               'No physical disk exhaustion or real model service was used.']}
        self.save('report.json',report)
        return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release',default='source-review/dist/NegoAgent-v2.0-g1.1-dev01')
    parser.add_argument('--old-release',default='source-review/dist/NegoAgent-v2.0-g1-rc2')
    parser.add_argument('--source-db',default='data/g1-cli-m1/negotiation-v2.db')
    parser.add_argument('--runtime-root',default='data/g1.1-tests/recovery-resume/dev01')
    parser.add_argument('--evidence-dir',default='规划/执行记录/G1.1/recovery-resume/dev01')
    audit=Audit(parser.parse_args())
    try:
        result=audit.run()
    except BaseException as exc:
        audit.save('report.json',{'status':'failed','error':repr(exc),'steps_completed':len(audit.steps),
                                 'release':str(audit.release),'evidence_retained':True})
        raise
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
