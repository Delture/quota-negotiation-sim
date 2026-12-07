import json
from pathlib import Path
import unittest

from legacy.baselines import RuleAgentPool, get_round_orders
from legacy.config import SCENARIOS, ENTERPRISES
from legacy.market import MarketEnv


def traces():
    cases = []
    for name in SCENARIOS:
        for index in range(5):
            environment = MarketEnv(name)
            pool = RuleAgentPool()
            logs = []
            for order in get_round_orders(index):
                views = {agent: environment.get_agent_view(agent) for agent in order}
                logs.append(environment.step(pool.decide_round(views), order))
            cases.append({'scenario': name, 'rotation': index, 'rounds': logs, 'final': environment.snapshot()})
    environment = MarketEnv('normal_100')
    half_offer = {'action': 'offer', 'direction': 'sell', 'to_id': 'A', 'qty': 1, 'comp': 0.5}
    first = environment.step({'E': half_offer}, list(ENTERPRISES))
    offer_id = next(event['offer_id'] for event in first['actions'] if event['status'] == 'registered')
    half = environment.step({'A': {'action': 'accept', 'offer_id': offer_id}}, list(ENTERPRISES))
    environment.reset_period(2, 85, 17)
    return {'cases': cases, 'half_compensation': half, 'period_reset': environment.snapshot()}


class FrozenLegacyTests(unittest.TestCase):
    def test_fifteen_rule_paths_half_compensation_and_period_reset(self):
        expected=json.loads((Path(__file__).parent/'fixtures/legacy_v1_2474a5b.json').read_text(encoding='utf-8'))
        actual=traces()
        for key,value in actual.items():
            self.assertEqual(value,expected[key])
        cut=next(x for x in actual['cases'] if x['scenario']=='cut_85' and x['rotation']==0)
        self.assertEqual(cut['final']['welfare'],633)
        self.assertEqual(sum(max(0,a['m']-a['quota']) for a in cut['final']['enterprises'].values()),7)
        self.assertEqual(actual['half_compensation']['trades'][0]['comp'],0.5)
