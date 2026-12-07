import json

from nego_v2.comparison import prepare
from nego_v2.evaluation import assert_invariants, initial_state
from nego_v2.policies import rule_action
from nego_v2.scenario import normalize, preset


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
    assert_invariants(config, initial_state(config))
    return config


def fake_decision(body):
    payload = json.loads(body['messages'][-1]['content'])
    if 'candidate_set' in payload:
        rows = [candidate for candidate in payload['candidate_set']['candidates'] if candidate['beta'] in (None, '1')]
        rank = {'accept': 0, 'counter': 1, 'reject': 2, 'offer': 3, 'pass': 4}
        chosen = min(enumerate(rows), key=lambda item: (rank[item[1]['action']['action']], item[0]))[1]
        result = {'candidate_id': chosen['candidate_id'], 'reason': '本机测试夹具按固定顺序选择候选'}
        if chosen['beta'] is not None:
            result['beta'] = chosen['beta']
        return result
    return {**rule_action(payload['view']), 'reason': '本机测试夹具输出协议动作'}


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
