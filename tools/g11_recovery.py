"""G1 copy-only migration and old-code rollback audit; originals are never opened writable."""
import sys
from pathlib import Path
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from runtime_paths import RuntimePaths
paths=RuntimePaths.create(runtime='data/g1.1-tests/recovery').activate()
from restore_backup import restore
from storage_v2 import Store
from contextlib import closing
from datetime import datetime,timezone
import hashlib,json,os,sqlite3,subprocess
from uuid import uuid4

def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def rows(path):
    with closing(sqlite3.connect(Path(path).as_uri()+'?mode=ro',uri=True)) as db:
        return {name:db.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall()
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'v2_%'")}

def main():
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid4().hex[:6]
    out=paths.directory(paths.workspace/'规划/执行记录/G1.1/recovery'/stamp)
    backup=paths.directory(paths.workspace/'data/backups/g1.1'/stamp)
    original=paths.workspace/'data/g1-cli-m1/negotiation-v2.db'
    report={'source':str(original),'original_sha256':sha(original),'status':'running'}
    try:
        frozen=backup/'g1-schema2.db'
        report['backup']=restore(original,frozen,paths)
        original_rows=rows(frozen)
        upgraded=backup/'g11-schema3.db'
        restore(frozen,upgraded,paths)
        for repeat in range(2):
            with closing(Store(upgraded,paths)) as store:
                assert store.conn.execute('PRAGMA user_version').fetchone()[0]==3
        after=rows(upgraded)
        assert all(after[name]==value for name,value in original_rows.items())
        assert len(list(backup.glob('backup-before-v3-*.db')))==1
        rollback=backup/'rollback-paired-schema2.db'
        restore(frozen,rollback,paths)
        old_source=ROOT/'dist/NegoAgent-v2.0-g1-rc2/source'
        code="""import sys,json
from contextlib import closing
from storage_v2 import Store,Conflict
from runtime_paths import RuntimePaths
p=RuntimePaths.create().activate()
with closing(Store(sys.argv[1],p)) as s:
 print(json.dumps({'schema':s.conn.execute('PRAGMA user_version').fetchone()[0],'sessions':len(s.list())}))
try: Store(sys.argv[2],p)
except Conflict as e:
 assert 'database_newer_than_application' in str(e)
else: raise AssertionError('old_application_accepted_new_schema')
"""
        cmd=[sys.executable,'-B','-c',code,str(rollback),str(upgraded)]
        result=subprocess.run(cmd,cwd=old_source,env={**os.environ,'PYTHONIOENCODING':'utf-8'},capture_output=True,text=True,encoding='utf-8')
        (out/'old-version-paired.log').write_text(result.stdout+result.stderr,encoding='utf-8')
        assert result.returncode==0,result.stderr
        rollback_rows=rows(rollback)
        assert all(rollback_rows[name]==value for name,value in original_rows.items())
        assert sha(original)==report['original_sha256']
        report.update(status='passed',migration_repeat=2,original_tables_unchanged=True,
                      old_application_reads_original_pair=True,old_application_refuses_schema3=True,
                      old_application_added_empty_tables=sorted(set(rollback_rows)-set(original_rows)),
                      original_unchanged=True,session_ids=[r[0] for r in original_rows['v2_sessions']],
                      paths={'backup':str(frozen),'upgraded':str(upgraded),'rollback':str(rollback)},
                      hashes={p.name:sha(p) for p in (frozen,upgraded,rollback)})
    except BaseException as exc:
        report.update(status='failed',error=str(exc));raise
    finally:
        (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'evidence':str(out),'report':report},ensure_ascii=False))

if __name__=='__main__':main()
