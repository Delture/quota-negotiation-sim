"""Sequential, reproducible rule-runtime load evidence; no model or UI latency claim.

Run one case in each fresh process so peak working-set measurements are per case.
The G1 predeclared cases are 20x100, 50x100, 100x100 and 100x1000.
"""
import sys
from pathlib import Path
import argparse
sys.dont_write_bytecode = True
_bootstrap = argparse.ArgumentParser(add_help=False)
_bootstrap.add_argument('--source-root', type=Path)
_source_args, _ = _bootstrap.parse_known_args()
ROOT = (_source_args.source_root or Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths
PATHS = RuntimePaths.create().activate()

import csv
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import os
import platform
import time
from uuid import uuid4

from evaluation import assert_invariants
from scenario import preset
from session import SessionService
from storage_v2 import Store

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


def memory():
    if os.name != 'nt':
        return {'measurement': 'unavailable_on_this_platform'}

    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                                                'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                                                'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return {'measurement': 'Windows GetProcessMemoryInfo; process working set includes Python and SQLite',
            'rss_bytes': counters.WorkingSetSize, 'peak_working_set_bytes': counters.PeakWorkingSetSize,
            'private_commit_bytes': counters.PrivateUsage}


def distribution(values):
    values = sorted(values)
    if not values:
        return {'count': 0}
    percentile = lambda p: values[max(0, math.ceil(p * len(values)) - 1)]
    return {'count': len(values), 'min_ms': values[0], 'p50_ms': percentile(.5), 'p95_ms': percentile(.95),
            'p99_ms': percentile(.99), 'max_ms': values[-1], 'mean_ms': sum(values) / len(values),
            'method': 'nearest-rank; sorted samples at ceil(p*n)-1, no warmup exclusion'}


def measured(function, repetitions=20):
    timings = []
    value = None
    for _ in range(repetitions):
        started = time.perf_counter()
        value = function()
        timings.append((time.perf_counter() - started) * 1000)
    return distribution(timings), value


class TimedService(SessionService):
    def __init__(self, store):
        super().__init__(store)
        self.cycle_timings = []

    def run_cycle(self, sid, cancel=None):
        started = time.perf_counter()
        result = super().run_cycle(sid, cancel)
        self.cycle_timings.append({'cycle': result['state']['cycle'], 'elapsed_ms': (time.perf_counter() - started) * 1000,
                                   'committed_state_version': result['committed_state_version'], 'last_seq': result['last_seq']})
        return result


def write_json(path, data):
    PATHS.checked(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def source_hashes():
    # All top-level runtime modules, including imported connection/projection code.
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(ROOT.glob('*.py'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agents', type=int, choices=(20, 50, 100), required=True)
    parser.add_argument('--cycles', type=int, choices=(100, 1000), required=True)
    parser.add_argument('--g11',action='store_true',help='Use versioned G1.1 concession rules and isolated evidence path')
    parser.add_argument('--energy',action='store_true',help='Use synthetic G1.2 single-slot kWh rules; no model calls')
    parser.add_argument('--source-root', type=Path, help='Read application modules from this frozen source tree')
    parser.add_argument('--output-root', type=Path, help='Workspace-confined parent for a new evidence directory')
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output_root = args.output_root or PATHS.workspace / ('规划/执行记录/G1.1/load' if args.g11 else '规划/执行记录/G1/load')
    output = PATHS.directory(output_root / f'rule-{args.agents}x{args.cycles}-{stamp}-{uuid4().hex[:6]}')
    database = output / 'runtime.db'
    config = preset('electricity', args.agents) if args.energy else preset(count=args.agents)
    config['name'] = f'G1规则负载 {args.agents}家 × {args.cycles}周期'
    config['run'].update(concurrency=4, cycle_limit=args.cycles, interval_ms=0)
    if args.g11 or args.energy:
        config['protocol_version']='continuous_v2.1'
        config['name']=f'G1.1新规则负载 {args.agents}家 × {args.cycles}周期'
        for agent in config['agents']:agent['policy']={'kind':'rule_concession','beta':1}
    if args.energy:
        config['name']=f'G1.2合成电量规则负载 {args.agents}家 × {args.cycles}周期'
    config['sources'].append({'kind': 'synthetic', 'source_ref': 'G1-执行记录.md:测试前固定负载',
                               'purpose': 'rule_load; not LLM capacity or UI latency'})
    baseline_memory = memory()
    store = Store(database, PATHS)
    service = TimedService(store)
    started, cpu_started = time.perf_counter(), time.process_time()
    progress_file = output / 'progress.jsonl'
    summary = {'agents': args.agents, 'requested_cycles': args.cycles, 'mode': 'rule',
               'output': str(output), 'database': str(database), 'started_at_utc': stamp,
               'hardware': {'platform': platform.platform(), 'processor': platform.processor(),
                            'machine': platform.machine(), 'logical_cpus': os.cpu_count(), 'python': sys.version},
               'baseline_memory': baseline_memory,
               'source_root': str(ROOT), 'source_sha256': source_hashes(),
               'benchmark_tool': {'path': str(Path(__file__).resolve()),
                                  'sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
               'limits': {'concurrency': 4, 'cycle_limit': args.cycles, 'interval_ms': 0},
               'measurement_contract': {'cycle': 'wall time entering shared SessionService.run_cycle through atomic commit and runtime bookkeeping',
                                        'queries': '20 local Store calls, nearest-rank percentiles; does not include HTTP/UI rendering',
                                        'reconnect': 'close service and SQLite store, reopen same persisted DB, replay latest 1000 events with pages <=200',
                                        'ui_commit_to_visible_p95': 'not_measured_here; separate browser/desktop evidence required',
                                        'memory': 'fresh Python process per case; Windows peak process working set, not Python-only allocations'}}
    try:
        snap = service.create(config)
        sid = snap['id']
        summary.update(session_id=sid, config_hash=snap['config']['config_hash'])
        summary['versions'] = {key: snap['config'].get(key) for key in
                               ('schema_version', 'model_version', 'protocol_version')}
        summary['policies'] = {agent['id']: agent['policy'] for agent in snap['config']['agents']}
        write_json(output / 'config.json', snap['config'])
        write_json(output / 'measurement-contract.json', summary)
        service.command(sid, {'type': 'start', 'command_id': 'benchmark-start'})
        last_report = 0
        with progress_file.open('w', encoding='utf-8') as progress:
            while True:
                snap = store.get(sid)
                elapsed = time.perf_counter() - started
                if elapsed - last_report >= 10 or snap['status'] not in ('running', 'pause_requested'):
                    record = {'elapsed_s': round(elapsed, 3), 'session_id': sid, 'cycle': snap['state']['cycle'],
                              'state_version': snap['committed_state_version'], 'last_seq': snap['last_seq'],
                              'status': snap['status'], 'memory': memory()}
                    line = json.dumps(record, ensure_ascii=False)
                    progress.write(line + '\n')
                    progress.flush()
                    print(line, flush=True)
                    last_report = elapsed
                if snap['status'] not in ('running', 'pause_requested'):
                    break
                time.sleep(.1)
        service.close()
        summary.update(run_wall_seconds=time.perf_counter() - started, process_cpu_seconds=time.process_time() - cpu_started,
                       status=snap['status'], reason=snap['reason'], committed_cycles=snap['state']['cycle'],
                       metrics=snap['metrics']['summary'], final_memory=memory())
        assert snap['status'] == 'completed' and snap['state']['cycle'] == args.cycles, snap
        assert_invariants(snap['config'], snap['state'])
        with store.lock:
            summary['event_count'] = store.conn.execute('SELECT count(*) FROM v2_events WHERE session_id=?', (sid,)).fetchone()[0]
            summary['sample_count'] = store.conn.execute('SELECT count(*) FROM v2_samples WHERE session_id=?', (sid,)).fetchone()[0]
            summary['call_count'] = store.conn.execute('SELECT count(*) FROM v2_calls WHERE session_id=?', (sid,)).fetchone()[0]
            previous_utilities, monotonic_failures = {}, 0
            for row in store.conn.execute("SELECT agent_id,json_extract(data,'$.utility') FROM v2_samples WHERE session_id=? ORDER BY agent_id,seq", (sid,)):
                utility = Decimal(row[1])
                if row[0] in previous_utilities and utility < previous_utilities[row[0]]:
                    monotonic_failures += 1
                previous_utilities[row[0]] = utility
            summary['negative_utility_steps'] = monotonic_failures
        aid = snap['config']['agents'][-1]['id']
        summary['selected_agent_id'] = aid
        queries = {}
        queries['current_state'], _ = measured(lambda: store.get(sid))
        queries['events_page_200'], page = measured(lambda: store.events(sid, after=max(0, snap['last_seq']-500), limit=200))
        assert len(page['events']) <= 200
        queries['series_tail_200'], series = measured(lambda: store.series(sid, aid, tail=200))
        assert len(series['points']) <= 200 and series['points'][-1]['cycle'] == args.cycles
        write_json(output / 'selected-agent-tail.json', series)
        write_json(output / 'event-page.json', page)
        with (output / 'cycle-wall.csv').open('w', newline='', encoding='utf-8-sig') as file:
            writer = csv.DictWriter(file, fieldnames=['cycle', 'elapsed_ms', 'committed_state_version', 'last_seq'])
            writer.writeheader()
            writer.writerows(service.cycle_timings)
        summary['cycle_wall'] = distribution([row['elapsed_ms'] for row in service.cycle_timings])
        summary['queries'] = queries
        store.close()
        reconnect_started = time.perf_counter()
        store = Store(database, PATHS)
        restored = store.get(sid)
        cursor, pages, events = max(0, restored['last_seq']-1000), 0, 0
        while True:
            page = store.events(sid, after=cursor, limit=200)
            assert len(page['events']) <= 200
            pages += 1
            events += len(page['events'])
            cursor = page['next_cursor']
            if not page['has_more']:
                break
        summary['reconnect'] = {'elapsed_ms': (time.perf_counter()-reconnect_started)*1000,
                                'pages': pages, 'events': events, 'last_cursor': cursor,
                                'status': restored['status'], 'metrics_identical': restored['metrics']==snap['metrics']}
        assert summary['reconnect']['metrics_identical']
        assert summary['call_count'] == 0 and monotonic_failures == 0
        store.close()
        summary['database_bytes'] = database.stat().st_size
        with database.open('rb') as stream:
            summary['database_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
        summary['functional_checks'] = {'completed_requested_cycles': True, 'bounded_event_page': True,
                                         'bounded_selected_series': True, 'zero_model_calls': True,
                                         'resource_and_payment_invariants': True, 'reopened_metrics_identical': True,
                                         'ui_search_and_three_charts': 'separate_ui_verification_required'}
        summary['source_sha256_after'] = source_hashes()
        summary['source_unchanged'] = summary['source_sha256'] == summary['source_sha256_after']
        assert summary['source_unchanged'], 'source_changed_during_benchmark'
        write_json(output / 'summary.json', summary)
        print(json.dumps({'result': 'complete', 'summary': str(output / 'summary.json'), 'session_id': sid,
                          'cycles': args.cycles, 'database_bytes': summary['database_bytes']}, ensure_ascii=False), flush=True)
        return 0
    except BaseException as exc:
        summary.update(status='benchmark_failed', error=f'{type(exc).__name__}: {exc}')
        write_json(output / 'summary.json', summary)
        raise
    finally:
        service.close()
        store.close()


if __name__ == '__main__':
    raise SystemExit(main())
