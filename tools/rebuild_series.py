"""Exclusively open a v2 workspace database and rebuild verifiable derived samples.

Close the desktop/backend first. Domain events, accounts and session rows are not
edited by rebuild_samples. Store startup still records interrupted running jobs.
"""
import argparse
import json
from pathlib import Path
import sys
from datetime import datetime, timezone
from uuid import uuid4
sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from nego_v2.runtime_paths import RuntimePaths
from nego_v2.storage_v2 import Store


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,required=True)
    parser.add_argument('--session-id',required=True)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args(argv)
    paths=RuntimePaths.create().activate()
    database=paths.checked(args.db)
    if not database.is_file():
        raise FileNotFoundError(database)
    report_path=paths.checked(args.report) if args.report else None
    if report_path and report_path.exists():
        raise FileExistsError(report_path)
    store=Store(database,paths)
    try:
        backup=database.parent/('backup-before-series-rebuild-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid4().hex[:8]+'.db')
        store.backup(backup)
        result=store.rebuild_samples(args.session_id)
        result.update(database=str(database),backup=str(backup),scope='derived_samples_only; closed runtime required')
        text=json.dumps(result,ensure_ascii=False,indent=2)
        if report_path:
            paths.directory(report_path.parent)
            report_path.write_text(text+'\n',encoding='utf-8')
        if hasattr(sys.stdout,'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8')
        print(text)
        return 0
    finally:
        store.close()


if __name__=='__main__':
    raise SystemExit(main())
