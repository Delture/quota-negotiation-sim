"""Read-only Store/query replay profile of an already closed desktop fixture.

Bypasses Store.__init__ so there is no migration, lock-file, WAL or status write.
Executes actual frozen Store methods with an immutable read-only sqlite handle.
This measures backend work, not an alternative UI acceptance or new load run.
"""
import argparse
import cProfile
import hashlib
import io
import json
from pathlib import Path
import pstats
import sqlite3
import sys
import threading
import time

sys.dont_write_bytecode=True


def sha(path):
    result=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):result.update(block)
    return result.hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('source-root','performance','database','output'):parser.add_argument('--'+key,required=True)
    args=parser.parse_args()
    source=Path(args.source_root).resolve();sys.path.insert(0,str(source))
    from runtime_paths import RuntimePaths
    from storage_v2 import Store
    import projections
    paths=RuntimePaths.create()
    performance_path=paths.checked(args.performance);database=paths.checked(args.database);output=paths.checked(args.output)
    if output.exists():raise FileExistsError(output)
    for suffix in ('-wal','-journal'):
        sidecar=Path(str(database)+suffix)
        if sidecar.exists() and sidecar.stat().st_size:raise ValueError('Requires closed/checkpointed database: '+str(sidecar))
    expected=json.loads(performance_path.read_text(encoding='utf-8'))
    sid=expected['session_id'];start=expected['replay_start_seq'];selected=expected['bounded_dom']['selected']
    report={'method':__doc__,'database':str(database),'source':str(source),'source_sha256':{p.name:sha(p) for p in source.glob('*.py')},
            'database_sha256_before':sha(database),'original_ui_performance':str(performance_path),'cursor_start':start,'selected':selected,'samples':[]}
    conn=sqlite3.connect(database.as_uri()+'?mode=ro&immutable=1',uri=True,check_same_thread=False)
    conn.row_factory=sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    store=Store.__new__(Store);store.conn=conn;store.lock=threading.RLock();store.path=database;store.paths=paths
    principal={'role':'observer','session_id':sid}
    profile=cProfile.Profile();profile.enable()
    try:
        events=[json.loads(row[0]) for row in conn.execute('SELECT data FROM v2_events WHERE session_id=? AND seq>? ORDER BY seq LIMIT 30',(sid,start))]
        for index,event in enumerate(events):
            seq=event['seq'];row={'seq':seq,'type':event['type'],'negotiation_id':event['payload'].get('negotiation_id'),
                                'original_ui_ms':expected['groups']['replay']['ms'][index],'stages':{}}
            def stage(name,fn):
                tick=time.perf_counter();value=fn();computed=time.perf_counter()
                encoded=json.dumps(value,ensure_ascii=False,separators=(',',':'))
                row['stages'][name]={'compute_ms':(computed-tick)*1000,'serialize_ms':(time.perf_counter()-computed)*1000,'bytes':len(encoded.encode('utf-8'))}
                return value
            stage('next_events',lambda:store.events(sid,after=seq-1,limit=200))
            stage('historical_snapshot',lambda:projections.snapshot(store.get(sid,seq),principal))
            stage('events_tail',lambda:store.events(sid,until=seq,tail=200,limit=200))
            for aid in selected:stage('series_'+aid,lambda aid=aid:store.series(sid,aid,until=seq,tail=200,limit=200))
            if row['negotiation_id']:stage('negotiation_chain',lambda:store.events(sid,until=seq,negotiation_id=row['negotiation_id'],limit=100))
            for aid in selected:stage('relations_'+aid,lambda aid=aid:store.relations(sid,aid,until=seq,limit=50))
            row['sum_compute_ms']=sum(value['compute_ms'] for value in row['stages'].values())
            row['sum_serialization_ms']=sum(value['serialize_ms'] for value in row['stages'].values())
            report['samples'].append(row)
            print(json.dumps({k:row[k] for k in ('seq','type','original_ui_ms','sum_compute_ms','sum_serialization_ms')}),flush=True)
        report['query_plans']={name:[tuple(row) for row in conn.execute('EXPLAIN QUERY PLAN '+query,params)] for name,query,params in [
            ('boundary','SELECT seq,state FROM v2_boundaries WHERE session_id=? AND seq<=? ORDER BY seq DESC LIMIT 1',(sid,start)),
            ('event_tail','SELECT data FROM v2_events WHERE session_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?',(sid,start-200,start,200)),
            ('chain','SELECT data FROM v2_events WHERE session_id=? AND seq>? AND seq<=? AND negotiation_id=? ORDER BY seq LIMIT ?',(sid,0,start,next((e['payload'].get('negotiation_id') for e in events if e['payload'].get('negotiation_id')),''),101)),
            ('relations','SELECT e.data FROM v2_relations r JOIN v2_events e ON e.session_id=r.session_id AND e.seq=r.seq WHERE r.session_id=? AND r.agent_id=? AND r.seq<=? ORDER BY r.seq DESC LIMIT ?',(sid,selected[0],start,51))]}
    finally:
        profile.disable();conn.close()
        stream=io.StringIO();pstats.Stats(profile,stream=stream).sort_stats('cumulative').print_stats(35);report['profile_cumulative']=stream.getvalue()
        report['database_sha256_after']=sha(database);report['database_unchanged']=report['database_sha256_before']==report['database_sha256_after']
        paths.directory(output.parent);output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    if not report['database_unchanged']:raise AssertionError('Read-only database unexpectedly changed')
    print(json.dumps({'report':str(output),'database_unchanged':True}))


if __name__=='__main__':main()
