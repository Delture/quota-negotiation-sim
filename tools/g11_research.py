"""Reproducible G1.1 engineering matrix and restricted deviation probes.

Uses a new local HTTP fake gateway owned by this process. Never connects to a
pre-existing service. All data, reports, profile and temporary files stay inside
the authorized workspace. This is not a real-model capability experiment.
"""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from runtime_paths import RuntimePaths

import argparse
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import platform
import threading
import time
from uuid import uuid4

from comparison import prepare, summary, report
from evaluation import assert_invariants
from policies import rule_action
from replay_v2 import collect, render
from scenario import normalize, preset
from session import SessionService
from storage_v2 import Store
from tools.recompute_export import verify


ENGINEERING_VERSION = 'g11_fake_http_matrix_v1'
PROBE_VERSION = 'restricted_beta_probe_v1'
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


def scenario_case(count, limited=False):
    config = preset('synthetic', count)
    config.update(name=f'G1.1 {count}家 ' + ('限供紧预算' if limited else '常规'), protocol_version='continuous_v2.1')
    config['run'].update(interval_ms=0, concurrency=4, retries=0, timeout_s=5,
                         cycle_limit=10, observation_window=10, max_calls=1000,
                         max_chain_messages=8, order_offset=0)
    if limited:
        for index, agent in enumerate(config['agents']):
            agent.update(initial_quota=8, B='32' if index % 2 == 0 else '24')
        config['resource'].update(total_supply=8 * count, public_pool=0)
    config = normalize(config)
    assert_invariants(config, __import__('evaluation').initial_state(config))
    return config


def fake_decision(body):
    """A declared fixture decision algorithm, not a language model."""
    payload = json.loads(body['messages'][-1]['content'])
    if 'candidate_set' in payload:
        rows = [c for c in payload['candidate_set']['candidates'] if c['beta'] in (None, '1')]
        rank = {'accept': 0, 'counter': 1, 'reject': 2, 'offer': 3, 'pass': 4}
        chosen = min(enumerate(rows), key=lambda item: (rank[item[1]['action']['action']], item[0]))[1]
        result = {'candidate_id': chosen['candidate_id'], 'reason': '本机HTTP假网关按固定顺序选择候选；仅验证工程流程'}
        if chosen['beta'] is not None:
            result['beta'] = chosen['beta']
        return result
    return {**rule_action(payload['view']), 'reason': '本机HTTP假网关输出协议动作；仅验证纯模型适配路径'}


@contextmanager
def fake_gateway(log_path):
    lock = threading.Lock()
    stats = {'requests': 0, 'errors': 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with lock:
                stats['requests'] += 1
                index = stats['requests']
            try:
                answer = fake_decision(body)
                text = json.dumps(answer, ensure_ascii=False)
                # Explicit fixture token values, not measured real tokenizer use.
                payload = {'choices': [{'message': {'content': text}}],
                           'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                                     'prompt_tokens_details': {'cached_tokens': 0}}}
                status = 200
            except Exception as exc:
                payload, status = {'error': type(exc).__name__ + ': ' + str(exc)}, 500
                with lock:
                    stats['errors'] += 1
            with lock:
                with log_path.open('a', encoding='utf-8') as handle:
                    handle.write(json.dumps({'index': index, 'path': self.path, 'request': body,
                                             'status': status, 'response': payload, 'fake_gateway': True}, ensure_ascii=False) + '\n')
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
    thread.start()
    try:
        yield {'name': 'G1.1工程验证专用HTTP假网关', 'base_url': f'http://127.0.0.1:{server.server_port}/v1',
               'model': 'g11-fixture-model-v1', 'fake_gateway': True, 'max_calls': 5000,
               'timeout_s': 5, 'retries': 0, 'max_tokens': 1024, 'concurrency': 4, 'context_chars': 100000,
               'temperature': 0, 'pricing': {'input_per_million': '1', 'output_per_million': '2',
               'cached_input_per_million': '0', 'currency': 'TEST', 'source': 'fixture_not_provider_price',
               'version': 'engineering-price-v1'}}, stats
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def verify_csv(path, config):
    """Recompute CSV account states from standalone scenario parameters."""
    agents = {a['id']: a for a in config['agents']}
    fee = Decimal(config['money']['base_fee'])
    previous = {}
    boundaries = defaultdict(dict)
    count = 0
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for row in csv.DictReader(handle):
            aid, quota = row['agent_id'], int(row['quota'])
            agent = agents[aid]
            paid, received = Decimal(row['comp_paid']), Decimal(row['comp_received'])
            bill = fee * quota + paid - received
            utility = Decimal(agent['a']) * min(quota, agent['m']) + Decimal(agent['b']) * max(quota - agent['m'], 0) \
                - Decimal(agent['h']) * max(agent['m'] - quota, 0) - bill
            baseline_q = agent['initial_quota']
            baseline = Decimal(agent['a']) * min(baseline_q, agent['m']) + Decimal(agent['b']) * max(baseline_q - agent['m'], 0) \
                - Decimal(agent['h']) * max(agent['m'] - baseline_q, 0) - fee * baseline_q
            expected = {'bill': bill, 'base_charge': fee * quota, 'net_transfer': paid - received,
                        'utility': utility, 'utility_gain': utility - baseline,
                        'baseline_utility': baseline, 'shortage': max(0, agent['m'] - quota),
                        'budget_headroom': Decimal(agent['B']) - bill}
            for key, value in expected.items():
                assert Decimal(row[key]) == value, (aid, row['event_seq'], key)
            assert 0 <= quota <= agent['d'] and bill <= Decimal(agent['B'])
            assert utility >= previous.get(aid, baseline), ('IR', aid, row['event_seq'])
            previous[aid] = utility
            if row['sample_kind'] in ('initial', 'cycle_end'):
                boundaries[row['event_seq']][aid] = (quota, paid - received)
            count += 1
    for seq, rows in boundaries.items():
        assert set(rows) == set(agents), ('missing boundary samples', seq)
        assert sum(v[0] for v in rows.values()) + config['resource']['public_pool'] == config['resource']['total_supply']
        assert sum(v[1] for v in rows.values()) == 0
    return {'verified': True, 'metric_points': count, 'boundaries': len(boundaries),
            'method': 'standalone_CSV_plus_scenario_Decimal_formula_no_application_evaluator'}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def run_one(service, store, config, folder, condition_id, label):
    folder.mkdir(parents=True, exist_ok=False)
    write_json(folder / 'requested-scenario.json', config)
    started = time.perf_counter()
    snap = None
    error = None
    try:
        snap = service.create(config)
        sid = snap['id']
        # Same shared cycle service, deliberately sequential for reproducibility.
        store.command(sid, {'command_id': uuid4().hex, 'type': 'start'})
        for cycle in range(10):
            snap = service.run_cycle(sid)
            if snap['status'] not in ('running', 'pause_requested'):
                break
    except Exception as exc:
        error = type(exc).__name__ + ': ' + str(exc)
        if snap:
            store.set_failed(snap['id'], error)
            snap = store.get(snap['id'])
    elapsed = time.perf_counter() - started
    if snap is None:
        result = {'condition_id': condition_id, 'status': 'creation_failed', 'session_id': None,
                  'requested_cycles': 10, 'observed_cycles': 0, 'error': error, 'label': label}
        write_json(folder / 'summary.json', result)
        return result
    data = collect(store, snap['id'], {'role': 'observer'})
    write_json(folder / 'scenario.json', data['session']['config'])
    for fmt in ('json', 'csv', 'html'):
        content, _ = render(data, fmt)
        (folder / ('replay.' + fmt)).write_bytes(content)
    try:
        recomputed = verify(data)
        recomputed['csv'] = verify_csv(folder / 'replay.csv', data['session']['config'])
    except Exception as exc:
        recomputed = {'verified': False, 'error': type(exc).__name__ + ': ' + str(exc)}
    result = summary(data, condition_id, elapsed)
    result.update(label=label, error=error, independent_recomputation=recomputed,
                  artifacts={f: str(folder / f) for f in ('scenario.json', 'replay.json', 'replay.csv', 'replay.html')})
    ids = [a['id'] for a in data['session']['config']['agents']]
    offset = config['run']['order_offset']
    result['actual_order_verified'] = all(row['order'] == ids[(row['cycle'] - 1 + offset) % len(ids):] + ids[:(row['cycle'] - 1 + offset) % len(ids)]
                                          for row in result['actual_order'])
    result['engineering_pass'] = (result['status'] == 'completed' and result['observed_cycles'] == 10 and recomputed['verified']
                                  and result['actual_order_verified']
                                  and (result['attempt_count'] == 0 if result['policy_kinds'] == ['rule_concession'] else result['attempt_count'] > 0))
    write_json(folder / 'summary.json', result)
    return result


def matrix_plan(connection_id, connection_version):
    rows = []
    for count in (2, 5, 8):
        for limited in (False, True):
            for offset in (0, 1):
                plan = prepare(scenario_case(count, limited), connection_id, connection_version, 10, offset)
                for condition in plan['conditions']:
                    rows.append({**condition, 'label': f'{count}-{"limited" if limited else "normal"}-order{offset}-{condition["kind"]}'})
    assert len(rows) == 36
    return rows


def run_matrix(service, store, output, connection):
    planned = matrix_plan(connection['connection_id'], connection['connection_version'])
    write_json(output / 'matrix-predeclared.json', {'version': ENGINEERING_VERSION, 'expected_runs': 36,
               'observation_cycles': 10, 'fake_gateway': True, 'conditions': planned,
               'acceptance': 'legal_initial_states; complete_10_cycles; exact_order; conservation_budget_IR; independent_JSON_CSV_recompute; faithful_strategy'})
    results = []
    for index, condition in enumerate(planned, 1):
        result = run_one(service, store, condition['scenario'], output / condition['label'], condition['condition_id'], condition['label'])
        results.append(result)
        write_json(output / 'matrix-progress.json', report(results, 36))
        print(json.dumps({'matrix': index, 'of': 36, 'label': condition['label'], 'session_id': result['session_id'],
                          'status': result['status'], 'passed': result.get('engineering_pass', False)}, ensure_ascii=False), flush=True)
    result = report(results, 36)
    result.update(version=ENGINEERING_VERSION, passed=all(r.get('engineering_pass') for r in results),
                  real_model_invoked=False, fake_gateway=True, deterministic_repeats_are_not_independent_samples=True)
    write_json(output / 'matrix-report.json', result)
    return result


def run_probes(service, store, output):
    declarations = [{'agents': n, 'replaced_actor': 'A', 'beta_set': ['0.5', '1', '2'],
                     'baseline_beta': '1', 'order_offset': 0, 'cycles': 10,
                     'other_agents': 'rule_concession_v1 beta=1; respond afresh, original actions are not frozen'} for n in (2, 5)]
    write_json(output / 'probes-predeclared.json', {'version': PROBE_VERSION, 'declarations': declarations})
    groups = []
    for declaration in declarations:
        runs = []
        for beta in declaration['beta_set']:
            config = prepare(scenario_case(declaration['agents']), observation_cycles=10)['conditions'][0]['scenario']
            config['agents'][0]['policy']['beta'] = beta
            config = normalize(config)
            label = f"probe-{declaration['agents']}-A-beta{beta}"
            run = run_one(service, store, config, output / label, label, label)
            run['deviating_beta'] = beta
            runs.append(run)
            print(json.dumps({'probe': label, 'session_id': run['session_id'], 'passed': run.get('engineering_pass', False)}, ensure_ascii=False), flush=True)
        baseline = next(r for r in runs if r['deviating_beta'] == '1')
        baseline_value = baseline.get('final_utilities', {}).get('A')
        base = Decimal(baseline_value) if baseline_value is not None else None
        comparisons = []
        for row in runs:
            value = row.get('final_utilities', {}).get('A')
            measured = value is not None and base is not None and row.get('engineering_pass') and baseline.get('engineering_pass')
            comparisons.append({'beta': row['deviating_beta'], 'session_id': row['session_id'], 'status': row['status'],
                                'final_utility': value, 'empirical_deviation_gain': str(Decimal(value) - base) if measured else None,
                                'missing_reason': None if measured else 'baseline_or_deviation_incomplete'})
        groups.append({'declaration': declaration, 'baseline_session_id': baseline['session_id'],
                       'comparisons': comparisons, 'runs': runs,
                       'interpretation': '受限策略集下的经验偏离收益；零收益不证明纳什均衡，未外推至真实模型'})
    result = {'version': PROBE_VERSION, 'groups': groups, 'expected_runs': 6,
              'passed': all(r.get('engineering_pass') for group in groups for r in group['runs']),
              'real_model_invoked': False, 'claim': 'restricted_strategy_empirical_deviation_only'}
    write_json(output / 'probe-report.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only', choices=('all', 'matrix', 'probes'), default='all')
    args = parser.parse_args()
    paths = RuntimePaths.create(runtime='data/g1.1-tests/research').activate()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = paths.directory(paths.workspace / '规划/执行记录/G1.1' / ('research-' + stamp + '-' + uuid4().hex[:8]))
    sources = sorted({str(p.relative_to(ROOT)).replace('\\', '/') for p in ROOT.glob('*.py')} |
                     {'tools/g11_research.py', 'tools/recompute_export.py', 'web/v2.html', 'web/v2.css', 'web/v2.js'})
    for name in sources:
        target = output / 'source' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    manifest = {'version': ENGINEERING_VERSION, 'output': str(output), 'command': 'python -B tools/g11_research.py --only ' + args.only,
                'python': sys.version, 'platform': platform.platform(), 'started_utc': stamp,
                'source_sha256': {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sources},
                'mode': args.only, 'real_model_invoked': False, 'external_novice_testing': 'not_performed', 'business_trial': 'not_performed'}
    write_json(output / 'manifest.json', manifest)
    store = Store(output / 'research.db', paths)
    service = SessionService(store)
    results = {}
    try:
        with fake_gateway(output / 'http-requests.jsonl') as (settings, stats):
            connection = service.connect(settings)
            write_json(output / 'connection-nonsecret.json', connection)
            if args.only in ('all', 'matrix'):
                results['matrix'] = run_matrix(service, store, output, connection)
            if args.only in ('all', 'probes'):
                results['probes'] = run_probes(service, store, output)
            results['http'] = deepcopy(stats)
            results['connection_costs'] = service.registry.summary(connection['connection_id'])
    finally:
        service.close()
        store.close()
    results['passed'] = all(value['passed'] for key, value in results.items() if key in ('matrix', 'probes'))
    results['source_unchanged_during_run'] = all(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest
                                              for name, digest in manifest['source_sha256'].items())
    write_json(output / 'report.json', results)
    manifest.update(ended_utc=datetime.now(timezone.utc).isoformat(), passed=results['passed'],
                    source_unchanged_during_run=results['source_unchanged_during_run'],
                    files={str(p.relative_to(output)): {'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                           for p in output.rglob('*') if p.is_file() and p.name not in ('manifest.json', 'research.db-shm', 'research.db-wal')})
    write_json(output / 'manifest.json', manifest)
    print(json.dumps({'output': str(output), 'passed': results['passed'], 'http': results['http'],
                      'source_unchanged_during_run': results['source_unchanged_during_run']}, ensure_ascii=False), flush=True)
    return 0 if results['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
