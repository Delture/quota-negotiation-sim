"""Isolated desktop upgrade/corruption drill using real packaged backends.

All writable copies are under a new workspace runtime/evidence root. Existing
UI runs and original desktop artifacts are read only. Never run the old root EXE.
"""
from __future__ import annotations
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.request import Request,build_opener,ProxyHandler
from uuid import uuid4

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths

OLD_HASH='817c50fd96f16592c01d719a8612170eeb4a41ee8b1f40d6bf4c883a6796c19e'


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def save(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def pid_gone(pid):
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32]
    kernel.OpenProcess.restype=ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
    kernel.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=kernel.OpenProcess(0x00100000,False,pid)
    if not handle:return ctypes.get_last_error()==87
    try:return kernel.WaitForSingleObject(handle,0)==0
    finally:kernel.CloseHandle(handle)


class Drill:
    def __init__(self,old_release,new_release,runtime,evidence):
        self.paths=RuntimePaths.create(ROOT.parent,runtime).activate()
        self.old=self.paths.checked(old_release);self.new=self.paths.checked(new_release)
        self.evidence=self.paths.checked(evidence)
        if self.evidence.exists() and any(self.evidence.iterdir()):raise FileExistsError('Use a fresh evidence directory')
        if self.paths.runtime.exists() and (self.paths.runtime/'negotiation-v2.db').exists():raise FileExistsError('Use a fresh runtime directory')
        self.paths.directory(self.evidence)
        self.env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        self.records=[]
        self.opener=build_opener(ProxyHandler({}))
        self.db=self.paths.runtime/'negotiation-v2.db'

    def note(self,kind,**data):
        self.records.append({'kind':kind,'time':time.time(),**data})
        save(self.evidence/'steps.json',self.records)
        print(json.dumps({'step':kind,**{k:v for k,v in data.items() if k in ('run_id','cache_hit','exit_code','runtime_dir')}},ensure_ascii=False),flush=True)

    def smoke(self,release,label,exe=None,expect_error=None):
        executable=exe or release/'NegoAgent-v2.0-check.exe'
        args=[str(executable),'--smoke-test','--workspace',str(self.paths.workspace),'--runtime-root',str(self.paths.runtime)]
        before={str(p) for p in (self.paths.workspace/'.agent_tmp').glob('nego-v2-listen-*')}
        start=time.perf_counter()
        result=subprocess.run(args,cwd=executable.parent,env=self.env,capture_output=True,text=True,encoding='utf-8',timeout=90,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        (self.evidence/(label+'-stdout.txt')).write_text(result.stdout,encoding='utf-8')
        (self.evidence/(label+'-stderr.txt')).write_text(result.stderr,encoding='utf-8')
        report=json.loads(result.stdout)
        after={str(p) for p in (self.paths.workspace/'.agent_tmp').glob('nego-v2-listen-*')}
        assert before==after,'Handshake temporary directories leaked'
        if expect_error:
            assert result.returncode!=0 and expect_error in report.get('error',''),report
        else:
            assert result.returncode==0 and report['home_status']==200 and report['backend_reaped'],report
            assert pid_gone(report['backend_pid']),report
            self.paths.checked(report['db_path']);self.paths.checked(report['runtime_dir'])
            manifest=json.loads((Path(report['runtime_dir'])/'runtime-manifest.json').read_text(encoding='utf-8'))
            assert all(sha(Path(report['runtime_dir'])/name)==value for name,value in manifest['files'].items())
            report['verified_runtime_files']=len(manifest['files'])
        report.update(exit_code=result.returncode,elapsed_seconds=time.perf_counter()-start,artifact_sha256=sha(executable))
        save(self.evidence/(label+'-verified.json'),report)
        self.note(label,**report)
        return report

    def backend(self,runtime_dir,callback,label):
        control=self.paths.directory(self.paths.workspace/'.agent_tmp'/('desktop-drill-'+uuid4().hex))
        port_file=control/'port';token_file=control/'token'
        executable=Path(runtime_dir)/'NegoBackend-v2.exe'
        with (self.evidence/(label+'-backend-stdout.txt')).open('w',encoding='utf-8') as out,(self.evidence/(label+'-backend-stderr.txt')).open('w',encoding='utf-8') as err:
            process=subprocess.Popen([str(executable),'--workspace',str(self.paths.workspace),'--runtime-root',str(self.paths.runtime),
                                      '--port','0','--port-file',str(port_file),'--token-file',str(token_file),'--no-browser'],
                                     cwd=executable.parent,env=self.env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline=time.monotonic()+30
                while not port_file.exists():
                    if process.poll() is not None:raise RuntimeError('Packaged backend exited '+str(process.returncode))
                    if time.monotonic()>deadline:raise TimeoutError('Backend not ready')
                    time.sleep(.05)
                base='http://127.0.0.1:'+port_file.read_text()
                token=token_file.read_text()
                def request(path,body=None):
                    req=Request(base+path,data=None if body is None else json.dumps(body).encode(),
                                headers={'Authorization':'Bearer '+token,'Content-Type':'application/json','Origin':base})
                    with self.opener.open(req,timeout=30) as response:return json.load(response)
                result=callback(request)
            finally:
                if port_file.exists():port_file.unlink()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=10);raise RuntimeError('Backend failed graceful exit')
                for remaining in control.iterdir():remaining.unlink()
                control.rmdir()
            assert pid_gone(process.pid)
            self.note(label+'-exit',backend_pid=process.pid,exit_code=process.returncode)
            return result

    def db_records(self,sid):
        with sqlite3.connect(self.db) as conn:
            integrity=conn.execute('PRAGMA integrity_check').fetchone()[0]
            assert integrity=='ok'
            row=conn.execute('SELECT config,state,status FROM v2_sessions WHERE id=?',(sid,)).fetchone()
            assert row
            events=[r[0] for r in conn.execute('SELECT data FROM v2_events WHERE session_id=? ORDER BY seq',(sid,))]
            samples=[list(r) for r in conn.execute('SELECT agent_id,seq,kind,data FROM v2_samples WHERE session_id=? ORDER BY agent_id,seq,kind',(sid,))]
            result={'config':json.loads(row[0]),'state':json.loads(row[1]),'status':row[2],'events':events,'samples':samples,'integrity_check':integrity}
            result['canonical_sha256']=hashlib.sha256(json.dumps(result,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            return result

    def run(self):
        assert sha(self.paths.workspace/'QuotaNegotiation.exe')==OLD_HASH
        immutable={str(p):sha(p) for release in (self.old,self.new) for p in release.glob('*.exe')}
        first=self.smoke(self.old,'01-old-first-start')
        def create(request):
            config=request('/api/v2/presets?name=cut_85&count=2')
            config.pop('request_id',None)
            config['run']['cycle_limit']=8;config['run']['interval_ms']=20
            config['name']='桌面升级恢复演练：旧开发版真实场次'
            snap=request('/api/v2/sessions',{'config':config,'request_id':'desktop-drill-create'})
            sid=snap['id']
            request('/api/v2/sessions/'+sid+'/commands',{'command_id':'desktop-drill-start','type':'start','expected_version':snap['state']['state_version']})
            end=time.monotonic()+30
            while time.monotonic()<end:
                snap=request('/api/v2/sessions/'+sid)
                if snap['status']=='completed':break
                time.sleep(.05)
            assert snap['status']=='completed' and snap['state']['cycle']==8,snap
            payload=request('/api/v2/sessions/'+sid+'/export?format=json')
            save(self.evidence/'old-version-export.json',payload)
            return sid
        sid=self.backend(first['runtime_dir'],create,'02-old-real-run')
        before=self.db_records(sid);save(self.evidence/'before-upgrade-records.json',before)
        with sqlite3.connect(self.db) as source,sqlite3.connect(self.evidence/'before-upgrade-backup.db') as target:source.backup(target)
        before_hash=sha(self.db)
        self.note('old-run-completed',run_id=sid,cycle=before['state']['cycle'],db_sha256=before_hash,canonical_sha256=before['canonical_sha256'])
        upgrade=self.smoke(self.new,'03-upgrade-to-new')
        assert first['runtime_dir']!=upgrade['runtime_dir']
        assert Path(first['runtime_dir']).is_dir(),'Old runtime unexpectedly removed'
        after=self.db_records(sid)
        assert after==before,'Committed run changed across upgrade'
        self.note('upgrade-records-identical',run_id=sid,before_db_sha256=before_hash,after_db_sha256=sha(self.db),canonical_sha256=after['canonical_sha256'])
        runtime=Path(upgrade['runtime_dir']);parent=runtime.parent
        original=(runtime/'web/v2.js').read_bytes()
        (runtime/'web/v2.js').write_bytes(original+b'\n// deliberate recoverable cache corruption, drill only\n')
        corrupted_hash=sha(runtime/'web/v2.js')
        count_before=len(list(parent.glob('.corrupt-*')))
        recovered=self.smoke(self.new,'04-repair-file-corruption')
        quarantines=list(parent.glob('.corrupt-*'))
        assert len(quarantines)==count_before+1
        assert sha(runtime/'web/v2.js')==hashlib.sha256(original).hexdigest()
        assert any(sha(p/'web/v2.js')==corrupted_hash for p in quarantines)
        assert self.db_records(sid)==before
        self.note('file-corruption-isolated',run_id=sid,quarantines=[str(p) for p in quarantines],preserved_data=True)
        (runtime/'web/v2.js').write_bytes(original+b'\n// simultaneous file and mutable-manifest corruption\n')
        manifest_path=runtime/'runtime-manifest.json'
        manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['files']['web/v2.js']=sha(runtime/'web/v2.js')
        save(manifest_path,manifest)
        count_before=len(quarantines)
        self.smoke(self.new,'05-repair-file-and-manifest-corruption')
        quarantines=list(parent.glob('.corrupt-*'))
        assert len(quarantines)==count_before+1 and self.db_records(sid)==before
        self.note('manifest-bound-to-embedded-runtime',run_id=sid,quarantines=[str(p) for p in quarantines],preserved_data=True)
        meta=json.loads((self.new/'build-manifest.json').read_text(encoding='utf-8'))
        archive_value=meta['runtime_archive'];archive=Path(archive_value['path'] if isinstance(archive_value,dict) else archive_value)
        payload=archive.read_bytes();image=(self.new/'NegoAgent-v2.0-check.exe').read_bytes()
        index=image.find(payload)
        assert index>=0,'Runtime bytes not found in copied executable'
        damaged=bytearray(payload);damaged[len(damaged)//2]^=1
        bad_dir=self.paths.directory(self.evidence/'corrupt-artifact-copy')
        (bad_dir/'runtime-corrupt.zip').write_bytes(damaged)
        bad_exe=bad_dir/'NegoAgent-v2.0-corrupt-check.exe'
        bad_exe.write_bytes(image[:index]+damaged+image[index+len(payload):])
        self.smoke(self.new,'06-reject-corrupt-embedded-runtime',exe=bad_exe,expect_error='SHA-256')
        assert self.db_records(sid)==before
        self.smoke(self.new,'07-normal-after-rejected-upgrade')
        assert self.db_records(sid)==before
        def replay(request):
            snap=request('/api/v2/sessions/'+sid)
            assert snap['state']==before['state']
            export=request('/api/v2/sessions/'+sid+'/export?format=json')
            save(self.evidence/'new-version-export.json',export)
            return {'id':sid,'cycle':snap['state']['cycle'],'status':snap['status']}
        replayed=self.backend(runtime,replay,'08-replay-preserved-run')
        assert all(sha(path)==value for path,value in immutable.items())
        assert sha(self.paths.workspace/'QuotaNegotiation.exe')==OLD_HASH
        result={'status':'passed','run_id':sid,'before_version':str(self.old),'after_version':str(self.new),
                'runtime_root':str(self.paths.runtime),'db_path':str(self.db),'replay':replayed,
                'committed_records_unchanged':True,'canonical_sha256':before['canonical_sha256'],
                'old_exe_sha256':OLD_HASH,'release_executables_unchanged':immutable,'quarantines':[str(p) for p in quarantines],
                'notes':['Isolated real run generated through old packaged backend HTTP API; not a UI task.','Corrupted cache copies and artifact copy retained as diagnostic evidence.','No original artifact, existing UI database, or historical backup was modified.']}
        save(self.evidence/'report.json',result)
        return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old-release',default='source-review/dist/NegoAgent-v2.0-g1-dev02')
    parser.add_argument('--new-release',default='source-review/dist/NegoAgent-v2.0-g1-ui02')
    parser.add_argument('--runtime-root',default='data/桌面 升级恢复演练')
    parser.add_argument('--evidence-dir',default='规划/执行记录/G1/desktop-recovery')
    args=parser.parse_args()
    drill=Drill(args.old_release,args.new_release,args.runtime_root,args.evidence_dir)
    try:
        result=drill.run()
    except BaseException as exc:
        save(drill.evidence/'report.json',{'status':'failed','error':str(exc),'completed_steps':len(drill.records),
                                         'runtime_root':str(drill.paths.runtime),'evidence_retained':True})
        raise
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
