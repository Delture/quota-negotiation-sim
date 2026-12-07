import json
from pathlib import Path
import unittest
from tools.freeze_legacy import traces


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
