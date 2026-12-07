"""Small, explicit three-condition experiments; not a general batch platform."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import hashlib
import json

from nego_v2.model_gateway import summarize_costs
from nego_v2.references import remaining_opportunities, WELFARE_SCOPE
from nego_v2.scenario import normalize


COMPARISON_VERSION = 'three_strategy_comparison_v1'
CONDITIONS = (('rule_concession', '纯规则', 'rule_concession_v1'),
              ('hybrid', '混合', 'hybrid_choice_v1'), ('model', '纯模型', 'model_direct_v1'))
LIMITS = ('工程对照，不构成真实模型能力或业务效果证据。',
          '同一场内企业、消息和周期不是相互独立样本；失败场次保留分母。',
          '三组原始信息权限相同；纯模型可提出候选表外条款，内部搜索限制不同。',
          '无成交、效用非降、受限偏离无收益均不证明纳什均衡；不以混合优于规则作为验收条件。')


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def instance_identity(config):
    """Economic/protocol instance and action opportunities, excluding policies."""
    return _hash({'protocol_version': config['protocol_version'], 'model_version': config['model_version'],
                  'resource': config['resource'], 'money': config['money'], 'utility_unit': config['utility_unit'],
                  'agents': [{key: value for key, value in agent.items() if key != 'policy'} for agent in config['agents']],
                  'run': config['run']})


def prepare(config, connection_id=None, connection_version=None, observation_cycles=10, order_offset=None):
    """Preview only: no save, model request, or run is started by this function."""
    if type(observation_cycles) is not int or not 1 <= observation_cycles <= 10000:
        raise ValueError('invalid_observation_window')
    common = deepcopy(config)
    common['protocol_version'] = 'continuous_v2.1'
    common.setdefault('run', {}).update(cycle_limit=observation_cycles, observation_window=observation_cycles)
    if order_offset is not None:
        common['run']['order_offset'] = order_offset
    common = normalize(common)
    identity = instance_identity(common)
    controls = {'instance_hash': identity, 'observation_cycles': observation_cycles,
                'order_offset': common['run'].get('order_offset', 0),
                'protocol_version': common['protocol_version'], 'opportunities_per_actor_per_cycle': 1,
                'retries': common['run']['retries'], 'timeout_s': common['run']['timeout_s'],
                'concurrency': common['run']['concurrency'], 'max_calls': common['run'].get('max_calls'),
                'model_cost_limit': common['run'].get('model_cost_limit', common['run'].get('cost_limit')),
                'same_original_information_permissions': True, 'identical_internal_search_space': False}
    rows = []
    for kind, label, version in CONDITIONS:
        copy = deepcopy(common)
        for agent in copy['agents']:
            policy = {'kind': kind, 'strategy_version': version}
            if kind in ('rule_concession', 'hybrid'):
                policy.update(beta='1', settings={'plan_length': 4, 'anchor_ratio': '0.25'})
            if kind != 'rule_concession' and connection_id:
                policy['connection_id'] = connection_id
                if connection_version is not None:
                    policy['connection_version'] = connection_version
            agent['policy'] = policy
        copy['name'] = common['name'] + ' · ' + label
        copy = normalize(copy)
        condition_id = _hash({'instance': identity, 'kind': kind, 'version': version,
                              'connection_id': connection_id if kind != 'rule_concession' else None,
                              'connection_version': connection_version if kind != 'rule_concession' else None})[:24]
        rows.append({'condition_id': condition_id, 'kind': kind, 'label': label, 'strategy_version': version,
                     'requires_connection': kind != 'rule_concession',
                     'ready': kind == 'rule_concession' or bool(connection_id),
                     'readiness_scope': 'connection_reference_present_only; runtime_checks_credentials_and_quota',
                     'scenario': copy, 'config': deepcopy(copy), 'instance_hash': identity,
                     'differences': {'policy_kind': kind, 'strategy_version': version,
                                    'model_requests': kind != 'rule_concession',
                                    'candidate_restriction': kind in ('rule_concession', 'hybrid')}})
    return {'comparison_version': COMPARISON_VERSION, 'comparison_id': _hash([r['condition_id'] for r in rows])[:24],
            'controls': controls, 'conditions': rows, 'notes': list(LIMITS), 'auto_started': False}


from nego_v2.electricity import precise_decimal


@precise_decimal
def welfare_reference(config):
    """The existing relaxed_dp_v1 bound, preserved under its original name."""
    fee = Decimal(config['money']['base_fee'])
    welfare = -sum(Decimal(a['h']) * a['m'] for a in config['agents'])
    blocks = []
    for agent in config['agents']:
        blocks.extend(((-(Decimal(agent['a']) + Decimal(agent['h']) - fee), agent['id'], 0, agent['m']),
                       (-(Decimal(agent['b']) - fee), agent['id'], 1, agent['d'] - agent['m'])))
    from nego_v2.electricity import supply_ticks
    supply = supply_ticks(config)
    for negative, aid, segment, capacity in sorted(blocks):
        if supply <= 0 or negative > 0:
            break
        qty = min(capacity, supply)
        welfare -= negative * qty
        supply -= qty
    return {'status': 'upper_bound', 'welfare': str(welfare), 'solver_version': 'relaxed_dp_v1',
            'scope': WELFARE_SCOPE + ' 电量模型参考另放松硬保底；公共池仍只作为松弛上界可用，不表示协议会出售。' if config['model_version']=='electricity_single_slot_v1' else WELFARE_SCOPE,
            'unused_supply': supply, 'quantity_encoding':'integer_quanta' if config['model_version']=='electricity_single_slot_v1' else 'integer_units'}


@precise_decimal
def summary(export, condition_id=None, elapsed_seconds=None, include_opportunities=True):
    """Summarize one actual authorized export, including unsuccessful outcomes."""
    snap = export['session']
    config, state, totals = snap['config'], snap['state'], snap['metrics']
    if any('B' not in a for a in config['agents']):
        raise PermissionError('comparison_requires_observer_export')
    events, attempts = export.get('events', []), export.get('attempts', [])
    counts = Counter(e['type'] for e in events)
    rows = totals['agents']
    initial_welfare = sum(Decimal(row['baseline_utility']) for row in rows.values())
    initial_shortage = sum(max(0, a['m'] - a['initial_quota']) for a in config['agents'])
    reference = welfare_reference(config)
    invalid_codes = {'invalid_format', 'invalid_identity', 'stale_generation', 'compensation_out_of_range',
                     'parse_error', 'unknown_candidate_id', 'candidate_beta_mismatch', 'own_constraint',
                     'own_budget_exceeded', 'own_utility_decrease', 'own_quota_invalid',
                     'counter_direction_reversal', 'chain_message_limit'}
    invalid = {}
    for event in events:
        code = event.get('payload', {}).get('code')
        if event['type'] in ('passed', 'blocked') and code in invalid_codes:
            invalid.setdefault(event.get('action_id') or f"seq:{event['seq']}", code)
    opportunities = len(config['agents']) * state['cycle']
    unique = {a['call_attempt_id']: a for a in attempts}
    token_fields = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'total_tokens')
    tokens = {field: {'known_sum': sum(a[field] for a in unique.values() if isinstance(a.get(field), int)),
                      'unknown_attempts': sum(not isinstance(a.get(field), int) for a in unique.values())}
              for field in token_fields}
    if elapsed_seconds is None and events:
        stamps = [datetime.fromisoformat(e['timestamp']) for e in events if e.get('timestamp')]
        elapsed_seconds = (max(stamps) - min(stamps)).total_seconds() if stamps else None
    actions = Counter(e.get('payload', {}).get('submitted', {}).get('action', 'unknown')
                      for e in events if e['type'] == 'action')
    strategy_versions = sorted({a['policy'].get('strategy_version', a['policy']['kind']) for a in config['agents']})
    actual_order = [{'cycle': e['cycle'], 'order': e['payload']['order']} for e in events if e['type'] == 'cycle_end']
    result = {'comparison_version': COMPARISON_VERSION, 'condition_id': condition_id,
              'session_id': snap['id'], 'status': snap['status'], 'reason': snap.get('reason'),
              'observed_cycles': state['cycle'], 'requested_cycles': config['run'].get('observation_window', config['run'].get('cycle_limit')),
              'agent_count': len(config['agents']), 'config_hash': config['config_hash'], 'instance_hash': instance_identity(config),
              'strategy_versions': strategy_versions, 'policy_kinds': sorted({a['policy']['kind'] for a in config['agents']}),
              'initial_welfare': str(initial_welfare), 'actual_welfare': totals['summary']['welfare'],
              'welfare_gain': str(Decimal(totals['summary']['welfare']) - initial_welfare),
              'welfare_reference': reference, 'gap_to_upper_bound': str(Decimal(reference['welfare']) - Decimal(totals['summary']['welfare'])),
              'initial_shortage': initial_shortage, 'final_shortage': totals['summary']['shortage'],
              'agent_gains': {aid: row['utility_gain'] for aid, row in rows.items()},
              'final_utilities': {aid: row['utility'] for aid, row in rows.items()},
              'trade_count': counts['trade'], 'event_counts': dict(counts), 'action_counts': dict(actions),
              'offer_count': counts['offer'], 'counter_count': counts['counter'], 'rejected_count': counts['rejected'],
              'expired_count': counts['expired'], 'blocked_count': counts['blocked'],
              'invalid_action_count': len(invalid), 'decision_opportunities': opportunities,
              'invalid_action_rate': str(Decimal(len(invalid)) / opportunities) if opportunities else None,
              'invalid_action_rate_denominator': 'committed_cycles_times_enterprises',
              'invalid_action_codes': sorted(invalid_codes),
              'invalid_action_counts_by_code': dict(sorted(Counter(invalid.values()).items())),
              'invalid_action_definition': 'distinct_action_ids_with_format_identity_candidate_own_constraint_or_protocol_violations; first_qualifying_code_per_action',
              'invalid_action_exclusions': ['expired_or_superseded_offer', 'settlement_counterparty_or_concurrent_account_constraint',
                                            'transport_timeout_cancellation_and_other_technical_failures'],
              'attempt_count': len(unique), 'attempt_results': dict(Counter(a['result'] for a in unique.values())),
              'tokens': tokens, 'costs': summarize_costs(attempts), 'elapsed_seconds': elapsed_seconds,
              'elapsed_scope': 'whole_observed_run_wall_time' if elapsed_seconds is not None else 'unavailable',
              'actual_order': actual_order, 'notes': list(LIMITS)}
    result.update(model_version=config['model_version'],metrics_version=totals['metrics_version'],
                  resource_unit=config['resource']['unit'],money_unit=config['money']['unit'],
                  utility_unit=config['utility_unit'],quantity_quantum=config['resource'].get('quantity_quantum','1'),
                  delivery_slot=config['resource']['delivery_slot'],
                  quantity_encoding='business_units')
    if config['model_version']=='electricity_single_slot_v1':
        from nego_v2.electricity import energy
        result.update(initial_shortage_quanta=initial_shortage,final_shortage_quanta=totals['summary']['shortage'],
                      initial_shortage_kwh=energy(config,initial_shortage),
                      final_shortage_kwh=energy(config,totals['summary']['shortage']),
                      initial_shortage=energy(config,initial_shortage),
                      final_shortage=energy(config,totals['summary']['shortage']),
                      delivery_start=config['resource']['delivery_start'],delivery_end=config['resource']['delivery_end'],
                      timezone=config['resource']['timezone'])
    if include_opportunities:
        result['remaining_opportunities'] = remaining_opportunities(config, state)
    return result


def report(rows, expected_count=None):
    """No superiority pass criterion; include failed and missing conditions."""
    count = len(rows) if expected_count is None else expected_count
    complete = [r for r in rows if r.get('status') == 'completed' and r.get('observed_cycles') == r.get('requested_cycles')]
    return {'comparison_version': COMPARISON_VERSION, 'expected_runs': count, 'recorded_runs': len(rows),
            'complete_observation_runs': len(complete), 'incomplete_or_failed_runs': len(rows) - len(complete),
            'missing_runs': max(0, count - len(rows)), 'independent_sample_unit': 'whole_scenario_run',
            'engineering_only': True, 'conditions': rows, 'notes': list(LIMITS)}


def assigned_sessions(plan, assignments):
    """Validate explicit condition assignments before loading any run data."""
    if not isinstance(assignments, list) or len(assignments) > len(CONDITIONS):
        raise ValueError('comparison_requires_up_to_three_condition_assignments')
    known = {row['condition_id'] for row in plan['conditions']}
    result = {}
    seen_sessions = set()
    for item in assignments:
        if not isinstance(item, dict) or set(item) != {'condition_id', 'session_id'}:
            raise ValueError('comparison_requires_condition_id_and_session_id')
        cid, sid = item['condition_id'], item['session_id']
        if not isinstance(cid, str) or cid not in known or cid in result:
            raise ValueError('comparison_unknown_or_duplicate_condition')
        if sid is not None and (not isinstance(sid, str) or not sid or len(sid) > 128):
            raise ValueError('comparison_invalid_session_id')
        if sid in seen_sessions:
            raise ValueError('comparison_duplicate_session')
        result[cid] = sid
        if sid is not None:
            seen_sessions.add(sid)
    return result


def report_plan(plan, assignments, exports):
    """Match actual runs to the saved three-condition plan, retaining all gaps.

    The HTTP caller supplies its durable plan, never a client-provided rewrite.
    A finished run with the wrong instance or policy is evidence of a mismatch,
    not a completed condition. Rebinding also disqualifies a fixed-model run.
    """
    assigned = assigned_sessions(plan, assignments)
    rows, checks = [], []
    enrichment = {'model', 'model_config_version', 'connection_config'}
    for condition in plan['conditions']:
        cid = condition['condition_id']
        sid = assigned.get(cid)
        check = {'condition_id': cid, 'expected_kind': condition['kind'],
                 'expected_strategy_version': condition['strategy_version'], 'session_id': sid,
                 'status': 'missing', 'matches': False, 'reasons': []}
        if sid is None:
            check['reasons'] = ['no_session_assigned']
            checks.append(check)
            continue
        data = exports[sid]
        snap, expected = data['session'], condition['scenario']
        actual = snap['config']
        reasons = []
        if instance_identity(actual) != condition['instance_hash']:
            reasons.append('instance_or_run_controls_mismatch')
        expected_policies = {a['id']: a['policy'] for a in expected['agents']}
        actual_policies = {a['id']: {k: v for k, v in a['policy'].items() if k not in enrichment}
                           for a in actual['agents']}
        if actual_policies != expected_policies:
            reasons.append('strategy_or_connection_version_mismatch')
        if snap.get('mixed_configuration') or any(e['type'] == 'connection_rebound' and
                e.get('payload', {}).get('mixed_configuration') for e in data.get('events', [])):
            reasons.append('connection_changed_during_run')
        row = summary(data, cid)
        row.update(expected_kind=condition['kind'], condition_matches=not reasons,
                   condition_mismatch_reasons=reasons)
        rows.append(row)
        complete = row['status'] == 'completed' and row['observed_cycles'] == row['requested_cycles']
        check.update(status='mismatched' if reasons else 'complete' if complete else 'incomplete',
                     matches=not reasons, reasons=reasons)
        checks.append(check)
    result = report(rows, len(plan['conditions']))
    complete = sum(c['status'] == 'complete' for c in checks)
    mismatched = sum(c['status'] == 'mismatched' for c in checks)
    result.update(comparison_id=plan['comparison_id'], controls=deepcopy(plan['controls']),
                  condition_checks=checks, complete_observation_runs=complete,
                  incomplete_or_failed_runs=sum(c['status'] == 'incomplete' for c in checks),
                  mismatched_runs=mismatched, matched_runs=sum(c['matches'] for c in checks),
                  missing_runs=sum(c['status'] == 'missing' for c in checks),
                  valid_three_strategy_comparison=complete == len(CONDITIONS),
                  validation_status='mismatched' if mismatched else 'complete' if complete == len(CONDITIONS) else 'incomplete')
    return result
