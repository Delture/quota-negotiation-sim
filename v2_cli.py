"""Reproducible v2 CLI using the same SessionService as the desktop."""
import argparse
import json
from pathlib import Path
import time
from uuid import uuid4
from nego_v2.runtime_paths import RuntimePaths
from nego_v2.storage_v2 import Store,dumps
from nego_v2.session import SessionService
from nego_v2.scenario import preset,normalize,import_csv
from nego_v2.replay_v2 import collect,render


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace')
    parser.add_argument('--runtime-root')
    parser.add_argument('--db')
    parser.add_argument('--scenario-file',type=Path)
    parser.add_argument('--csv-file',type=Path)
    parser.add_argument('--preset',default='cut_85')
    parser.add_argument('--agents',type=int)
    parser.add_argument('--cycles',type=int,default=10)
    parser.add_argument('--mode',choices=['rule','mock'],default='rule')
    parser.add_argument('--export',type=Path)
    args=parser.parse_args(argv)
    paths=RuntimePaths.create(args.workspace,args.runtime_root).activate()
    db=paths.checked(args.db or paths.runtime/'negotiation-v2.db')
    output=paths.checked(args.export) if args.export else None
    config=json.loads(args.scenario_file.read_text(encoding='utf-8-sig')) if args.scenario_file else preset(args.preset,args.agents)
    if args.csv_file: config=import_csv(args.csv_file.read_text(encoding='utf-8-sig'),config)
    config['run']['cycle_limit']=args.cycles
    config['run']['interval_ms']=0
    if not args.scenario_file:
        for agent in config['agents']: agent['policy']={'kind':args.mode}
    config=normalize(config)
    store=Store(db,paths)
    service=SessionService(store)
    try:
        snap=service.create(config)
        sid=snap['id']
        service.command(sid,{'command_id':uuid4().hex,'type':'start','expected_version':0})
        while True:
            snap=store.get(sid)
            if snap['status'] not in ('created','running','pause_requested'):break
            time.sleep(.02)
        if output:
            paths.directory(output.parent)
            format=output.suffix.lstrip('.')
            data,content_type=render(collect(store,sid,{'role':'observer'}),format)
            output.write_bytes(data)
        print(dumps({'session_id':sid,'status':snap['status'],'cycle':snap['state']['cycle'],'summary':snap['metrics']['summary'],
                     'config_hash':config['config_hash'],'db':str(db),'export':str(output) if output else None}))
        return 0 if snap['status']=='completed' else 1
    finally:
        service.close()
        store.close()


if __name__=='__main__':raise SystemExit(main())
