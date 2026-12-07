"""Restore a consistent SQLite backup to a NEW workspace database; never overwrite history."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from nego_v2.runtime_paths import RuntimePaths


def restore(source,destination,paths):
    source=Path(source).resolve()
    destination=paths.checked(destination)
    if not source.is_file(): raise FileNotFoundError(source)
    wal,shm=Path(str(source)+'-wal'),Path(str(source)+'-shm')
    if wal.exists() and wal.stat().st_size and not shm.exists():
        raise ValueError('source_wal_without_shm: 先由拥有该库的应用提供一致性备份，避免只读连接创建侧文件')
    if destination.exists() or Path(str(destination)+'.owner').exists(): raise FileExistsError(destination)
    paths.directory(destination.parent)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src:
        check=src.execute('PRAGMA integrity_check').fetchone()[0]
        if check!='ok': raise ValueError('source_integrity_failed: '+check)
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('restore_integrity_failed')
            version=dst.execute('PRAGMA user_version').fetchone()[0]
            count=dst.execute('SELECT COUNT(*) FROM v2_sessions').fetchone()[0] if version in (2,3,4) else None
    return {'source':str(source),'restored':str(destination),'integrity_check':'ok','schema_version':version,'sessions':count,
            'retention':'source and existing databases preserved'}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    args=parser.parse_args()
    paths=RuntimePaths.create().activate()
    print(json.dumps(restore(args.source,args.destination,paths),ensure_ascii=False,indent=2))
