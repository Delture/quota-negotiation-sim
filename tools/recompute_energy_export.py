"""Independently verify an authorized electricity replay JSON and matching CSV.

Only the Python standard library is used for verification. No imports from the
model, valuation, scenario, conversion, or reference implementations are made.
Reconstruction uses physical kWh fields and per-kWh prices from the export.
"""
import argparse
from copy import deepcopy
import csv
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import io
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
MODEL = 'electricity_single_slot_v1'
METRICS = 'electricity_metrics_v1'


class VerificationError(ValueError):
    pass


def need(condition, label):
    if not condition:
        raise VerificationError(label)


def decimal(value, label):
    need(isinstance(value, (str, int, Decimal)) and not isinstance(value, bool), label + ': decimal string/integer required')
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise VerificationError(label + ': invalid decimal') from None
    need(result.is_finite(), label + ': nonfinite value')
    return result


def equal(actual, expected, label):
    need(decimal(actual, label) == Decimal(expected), label + ': mismatch')


def verify(data, csv_text=None):
    # Independent higher precision than the implementation under test.
    with localcontext() as context:
        context.prec = 100
        return _verify(data, csv_text)


def _verify(data, csv_text):
    need(data.get('format_version') == 'nego_replay_v2', 'unsupported replay format')
    session = data['session']
    config = session['config']
    need(config.get('model_version') == MODEL, 'electricity model required; use legacy recomputer for old quota exports')
    need(data.get('metrics_version') == METRICS, 'electricity metrics version required')
    need(session.get('authorization', {}).get('role', 'observer') == 'observer', 'authorized full observer export required')
    semantic = deepcopy(config)
    saved_hash = semantic.pop('config_hash', None)
    semantic['agents'] = sorted(semantic['agents'], key=lambda a: a['id'])
    computed_hash = hashlib.sha256(json.dumps(semantic, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
    need(saved_hash == computed_hash, 'frozen config hash mismatch')
    agents = {a['id']: a for a in config['agents']}
    need(len(agents) == len(config['agents']) and bool(agents), 'duplicate or missing enterprise IDs')
    required = ('initial_energy', 'hard_min_energy', 'target_energy', 'max_energy', 'budget_cny',
                'value_before_target_per_kwh', 'value_after_target_per_kwh', 'shortfall_penalty_per_kwh')
    need(all(all(key in a for key in required) for a in agents.values()), 'authorized complete physical enterprise parameters required')
    resource, money = config['resource'], config['money']
    need(resource.get('kind') == 'electricity_energy' and resource.get('unit') == 'kWh', 'resource unit mismatch')
    need(money.get('currency') == 'CNY' and money.get('budget_basis') == 'net_bill', 'financial interpretation mismatch')
    q = decimal(resource['quantity_quantum'], 'quantum')
    need(q > 0, 'nonpositive quantum')
    supply, reserve = decimal(resource['total_supply'], 'supply'), decimal(resource['public_pool'], 'reserve')
    fee = decimal(money['base_price_per_kwh'], 'base tariff')
    cap = decimal(money['max_compensation_per_kwh'], 'compensation ceiling')
    need(min(supply, reserve, fee, cap) >= 0, 'negative resource or tariff')
    equal(resource['total_supply_quanta'], supply / q, 'supply quantum alias')
    equal(resource['public_pool_quanta'], reserve / q, 'reserve quantum alias')
    equal(money['base_fee'], fee * q, 'base price quantum alias')
    equal(money['max_comp_per_unit'], cap * q, 'compensation price quantum alias')
    initial = {aid: decimal(a['initial_energy'], aid + '.initial_energy') for aid, a in agents.items()}
    accounts = {aid: dict(energy=e, paid=Decimal(0), received=Decimal(0)) for aid, e in initial.items()}
    for aid, agent in agents.items():
        minimum, target, maximum = (decimal(agent[k], aid + '.' + k) for k in ('hard_min_energy', 'target_energy', 'max_energy'))
        need(0 <= minimum <= target <= maximum and minimum <= initial[aid] <= maximum, aid + ': initial hard boundaries')
        for key in ('initial_energy', 'hard_min_energy', 'target_energy', 'max_energy'):
            ticks = decimal(agent[key], aid + '.' + key) / q
            need(ticks == ticks.to_integral_value(), aid + ': off-grid ' + key)
        need(decimal(agent['value_after_target_per_kwh'], aid + '.b') <= decimal(agent['value_before_target_per_kwh'], aid + '.a') + decimal(agent['shortfall_penalty_per_kwh'], aid + '.h'), aid + ': nonconcave value function')
        for alias, field in (('initial_quota', 'initial_energy'), ('hard_min_quota', 'hard_min_energy'), ('m', 'target_energy'), ('d', 'max_energy')):
            equal(agent[alias], Decimal(agent[field]) / q, aid + ': ' + alias + ' quantum alias')
        for alias, field in (('a', 'value_before_target_per_kwh'), ('b', 'value_after_target_per_kwh'), ('h', 'shortfall_penalty_per_kwh')):
            equal(agent[alias], Decimal(agent[field]) * q, aid + ': ' + alias + ' rate alias')
        equal(agent['B'], Decimal(agent['budget_cny']), aid + ': budget alias')

    def compute(aid):
        a, account = agents[aid], accounts[aid]
        e, target = account['energy'], Decimal(a['target_energy'])
        base = fee * e
        net = account['paid'] - account['received']
        bill = base + net
        value = Decimal(a['value_before_target_per_kwh']) * min(e, target)
        value += Decimal(a['value_after_target_per_kwh']) * max(e - target, 0)
        value -= Decimal(a['shortfall_penalty_per_kwh']) * max(target - e, 0)
        return dict(energy_kwh=e, quota=e / q, shortage_kwh=max(target - e, 0), shortage=max(target - e, 0) / q,
                    base_charge=base, comp_paid=account['paid'], comp_received=account['received'], net_transfer=net,
                    bill=bill, utility=value - bill, budget_headroom=Decimal(a['budget_cny']) - bill,
                    B=Decimal(a['budget_cny']), d=Decimal(a['max_energy']) / q, m=target / q,
                    initial_energy=initial[aid], hard_min_energy=Decimal(a['hard_min_energy']), target_energy=target,
                    max_energy=Decimal(a['max_energy']), quantity_quantum=q)

    baseline = {aid: compute(aid)['utility'] for aid in agents}

    def check_row(row, aid, label):
        expected = compute(aid)
        expected.update(baseline_utility=baseline[aid], utility_gain=expected['utility'] - baseline[aid])
        for field, value in expected.items():
            need(field in row, label + ': missing ' + field)
            equal(row[field], value, label + '.' + field)
        for field, value in (('resource_unit', 'kWh'), ('money_unit', 'CNY'), ('utility_unit', 'CNY'),
                             ('metrics_version', METRICS), ('model_version', MODEL), ('budget_basis', 'net_bill')):
            need(row.get(field) == value, label + '.' + field)
        for field in ('delivery_start', 'delivery_end', 'timezone', 'delivery_slot'):
            need(row.get(field) == resource[field], label + '.' + field)
        need(expected['hard_min_energy'] <= expected['energy_kwh'] <= expected['max_energy'], label + ': hard boundary failed')
        need(expected['budget_headroom'] >= 0, label + ': net-bill budget exceeded')
        need(expected['comp_paid'] >= 0 and expected['comp_received'] >= 0, label + ': negative cumulative compensation')

    def invariants(label):
        equal(sum((a['energy'] for a in accounts.values()), Decimal(0)) + reserve, supply, label + ': resource conservation')
        equal(sum((a['paid'] - a['received'] for a in accounts.values()), Decimal(0)), 0, label + ': compensation conservation')
        for aid in agents:
            row = compute(aid)
            need(row['hard_min_energy'] <= row['energy_kwh'] <= row['max_energy'], label + ': hard boundary ' + aid)
            need(row['budget_headroom'] >= 0, label + ': net-bill budget ' + aid)

    def check_metrics(value, label, trade_count):
        need(set(value['agents']) == set(agents), label + ': full enterprise coverage')
        for aid, row in value['agents'].items():
            check_row(row, aid, label + '.' + aid)
        rows = {aid: compute(aid) for aid in agents}
        summary = value['summary']
        expected = dict(allocated_energy_kwh=supply - reserve, total_supply_kwh=supply, public_pool_kwh=reserve,
                        shortage_kwh=sum((r['shortage_kwh'] for r in rows.values()), Decimal(0)),
                        welfare=sum((r['utility'] for r in rows.values()), Decimal(0)),
                        utility_gain=sum((rows[aid]['utility'] - baseline[aid] for aid in agents), Decimal(0)),
                        net_transfer=Decimal(0), trade_count=trade_count, agent_count=len(agents))
        for field, value in expected.items():
            equal(summary[field], value, label + '.summary.' + field)

    invariants('initial')
    series = data['series']
    samples = {}
    for point in series:
        key = (point['agent_id'], point['event_seq'])
        need(key not in samples, 'duplicate sample key')
        samples[key] = point
    snapshots = {}
    for item in data.get('snapshots', []):
        seq = item['seq']
        need(seq not in snapshots, 'duplicate snapshot seq')
        snapshots[seq] = item
    checked_samples, checked_snapshots = set(), set()
    last_seq, completed_cycles, trades = 0, 0, 0
    seen_initial = False
    settled_offers = set()
    events = data['events']
    for event in events:
        seq = event['seq']
        label = f'event {seq}'
        need(type(seq) is int and seq == last_seq + 1, label + ': observer event sequence missing or reordered')
        last_seq = seq
        payload = event['payload']
        kind = event['type']
        if kind == 'initial':
            need(not seen_initial and seq == 1, 'initial event must occur once at seq 1')
            need(payload.get('config_hash') == saved_hash, 'initial event config hash mismatch')
            seen_initial = True
        if kind == 'trade':
            need(seen_initial, label + ': trade before initial state')
            buyer, seller = payload['buyer_id'], payload['seller_id']
            need(buyer in agents and seller in agents and buyer != seller, label + ': invalid participants')
            offer_id = event['offer_id']
            need(offer_id not in settled_offers, label + ': duplicate settlement')
            settled_offers.add(offer_id)
            qty = payload['qty']
            need(type(qty) is int and qty > 0, label + ': invalid quantity ticks')
            amount = q * qty
            equal(payload['quantity_kwh'], amount, label + ': physical quantity')
            comp = decimal(payload['comp'], label + '.comp')
            need(comp >= 0 and comp == comp.quantize(Decimal('.01')) and comp <= cap * amount, label + ': compensation grid or cap')
            # Unit price is a derived 60-significant-digit quotient and may
            # repeat; the authoritative cent compensation remains exact.
            with localcontext() as quotient_context:
                quotient_context.prec = 60
                expected_price = comp / amount
            equal(payload['unit_price_per_kwh'], expected_price, label + ': compensation price per kWh')
            need(payload.get('quantity_unit') == 'kWh' and payload.get('compensation_currency') == 'CNY', label + ': trade units')
            before = {aid: compute(aid) for aid in (buyer, seller)}
            for aid in before:
                check_row(payload['before'][aid], aid, label + '.before.' + aid)
            accounts[buyer]['energy'] += amount
            accounts[seller]['energy'] -= amount
            accounts[buyer]['paid'] += comp
            accounts[seller]['received'] += comp
            for aid in before:
                check_row(payload['after'][aid], aid, label + '.after.' + aid)
                delta = compute(aid)['utility'] - before[aid]['utility']
                need(delta >= 0, label + ': individual rationality failed ' + aid)
                equal(payload['delta_utility'][aid], delta, label + ': utility delta ' + aid)
            equal(payload['delta_welfare'], sum((compute(aid)['utility'] - before[aid]['utility'] for aid in before), Decimal(0)), label + ': welfare delta')
            trades += 1
            invariants(label)
        if kind in ('initial', 'trade', 'cycle_end'):
            sampled = agents if kind != 'trade' else (payload['buyer_id'], payload['seller_id'])
            for aid in sampled:
                key = (aid, seq)
                need(key in samples, label + ': missing sample ' + aid)
                point = samples[key]
                need(point['session_id'] == session['id'], label + ': wrong sample session')
                expected_kind = 'event_after' if kind == 'trade' else kind
                need(point['sample_kind'] == expected_kind and point['cycle'] == event['cycle'] and point['state_version'] == event['state_version'], label + ': sample cursor/version mismatch')
                check_row(point, aid, label + '.sample.' + aid)
                checked_samples.add(key)
            invariants(label)
        if kind == 'cycle_end':
            need(event['cycle'] == completed_cycles + 1, label + ': skipped cycle boundary')
            completed_cycles = event['cycle']
        if seq in snapshots:
            item = snapshots[seq]
            need(item.get('event_seq') == seq, label + ': snapshot cursor')
            check_metrics(item['metrics'], label + '.snapshot.metrics', trades)
            need(item['state']['trade_count'] == trades, label + ': snapshot trade count')
            for aid in agents:
                account = item['state']['accounts'][aid]
                for field, value in (('quota', accounts[aid]['energy'] / q), ('comp_paid', accounts[aid]['paid']), ('comp_received', accounts[aid]['received'])):
                    equal(account[field], value, label + '.snapshot.account.' + aid + '.' + field)
            checked_snapshots.add(seq)
    need(seen_initial, 'missing initial state')
    need(checked_samples == set(samples), 'samples outside authoritative initial/trade/cycle events')
    need(checked_snapshots == set(snapshots), 'snapshot beyond exported cursor')
    need(data.get('read_range', {}).get('to_seq') == last_seq and data.get('next_cursor') == last_seq, 'export cursor mismatch')
    check_metrics(session['metrics'], 'final metrics', trades)
    need(session['state']['trade_count'] == trades, 'final trade count')
    for aid in agents:
        final = session['state']['accounts'][aid]
        equal(final['quota'], accounts[aid]['energy'] / q, 'final quota ' + aid)
        equal(final['comp_paid'], accounts[aid]['paid'], 'final paid ' + aid)
        equal(final['comp_received'], accounts[aid]['received'], 'final received ' + aid)
    csv_rows = None
    if csv_text is not None:
        reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
        headers = reader.fieldnames or []
        need(len(headers) == len(set(headers)), 'CSV duplicate columns')
        need(set(('session_id', 'agent_id', 'event_seq', 'energy_kwh', 'quantity_quantum', 'utility', 'bill', 'hard_min_energy', 'model_version')) <= set(headers), 'CSV missing required physical columns')
        seen = set()
        for row in reader:
            need(None not in row and all(value is not None for value in row.values()), 'CSV malformed column count')
            try:
                csv_aid = row['agent_id']
                if csv_aid.startswith(("'=", "'+", "'@")):
                    csv_aid = csv_aid[1:]
                key = (csv_aid, int(row['event_seq']))
            except ValueError:
                raise VerificationError('CSV invalid event sequence') from None
            need(key in samples and key not in seen, 'CSV unexpected or duplicate sample key')
            point = samples[key]
            for field in headers:
                expected = point.get(field, '')
                expected = '' if expected is None else str(expected)
                if isinstance(point.get(field), str) and expected.startswith(('=', '+', '@')):
                    expected = "'" + expected
                need(row[field] == expected, f'CSV {key}.{field}: differs from exact JSON sample')
            seen.add(key)
        need(seen == set(samples), 'CSV missing JSON samples')
        csv_rows = len(seen)
    return dict(verified=True, session_id=session['id'], model_version=MODEL, metrics_version=METRICS,
                cursor_seq=last_seq, completed_cycles=completed_cycles, trades=trades, events=len(events),
                metric_points=len(checked_samples), snapshots=len(checked_snapshots), csv_rows=csv_rows,
                csv_verified=csv_text is not None, independent_decimal_recomputation=True,
                calculation_precision=100, input_basis='external_kWh_fields_and_per_kWh_prices',
                scope='资源/补偿守恒、硬边界、净账单预算、逐笔IR、完整样本/快照与可选CSV；不验证电网潮流或真实利润')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path)
    parser.add_argument('--csv', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    paths = None
    if args.report:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from nego_v2.runtime_paths import RuntimePaths
        paths = RuntimePaths.create().activate()
        target = paths.checked(args.report)
        if target.exists():
            raise FileExistsError('report already exists; choose a fresh evidence path')
    source = args.export.read_bytes()
    csv_source = args.csv.read_bytes() if args.csv else None
    try:
        result = verify(json.loads(source.decode('utf-8-sig')), csv_source.decode('utf-8-sig') if csv_source else None)
        code = 0
    except (VerificationError, KeyError, TypeError, ValueError, InvalidOperation) as exc:
        result = dict(verified=False, error=str(exc), error_type=type(exc).__name__, independent_decimal_recomputation=True)
        code = 1
    result.update(export_sha256=hashlib.sha256(source).hexdigest(),
                  csv_sha256=hashlib.sha256(csv_source).hexdigest() if csv_source is not None else None,
                  verifier_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        paths.directory(target.parent)
        target.write_text(text + '\n', encoding='utf-8')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print(text)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
