"""Cross-check discrete Nash diagnostics against exhaustive q,p enumeration."""
from copy import deepcopy
from decimal import Decimal
import unittest

from nego_v2.evaluation import evaluate_trade, initial_state
from nego_v2.references import bilateral_nash, remaining_opportunities
from nego_v2.scenario import normalize, preset


def teaching(budget='100', gain='12', loss='4', precision=0):
    config = preset('synthetic', 2)
    config['money'].update(base_fee='0', max_comp_per_unit='20', precision=precision)
    config['resource'].update(total_supply=1, public_pool=0)
    config['agents'][0].update(d=1, m=1, initial_quota=0, a=gain, b='0', h='0', B=budget)
    config['agents'][1].update(d=1, m=1, initial_quota=1, a=loss, b='0', h='0', B='100')
    return normalize(config)


def exhaustive(config, state):
    a, b = [row['id'] for row in config['agents']]
    agents = {row['id']: row for row in config['agents']}
    eta = Decimal(1).scaleb(-config['money']['precision'])
    best, feasible, strict = Decimal(0), 0, False
    for buyer, seller in ((a, b), (b, a)):
        for qty in range(1, min(agents[buyer]['d'] - state['accounts'][buyer]['quota'], state['accounts'][seller]['quota']) + 1):
            for step in range(int(Decimal(config['money']['max_comp_per_unit']) * qty / eta) + 1):
                result = evaluate_trade(config, state, {'buyer_id': buyer, 'seller_id': seller, 'qty': qty, 'comp': str(eta * step)})
                if result['ok']:
                    feasible += 1
                    gains = [Decimal(value) for value in result['delta_utility'].values()]
                    best = max(best, gains[0] * gains[1])
                    strict |= sum(gains) > 0
    return best, feasible, strict


class ReferenceTests(unittest.TestCase):
    def test_teaching_midpoint_and_budget_clipping(self):
        for budget, price, product in (('100', '8', '16'), ('6', '6', '12')):
            config = teaching(budget)
            result = bilateral_nash(config, initial_state(config), 'A', 'B')
            self.assertEqual(result['best']['comp'], price)
            self.assertEqual(Decimal(result['max_product']), Decimal(product))
            self.assertTrue(result['complete'])

    def test_all_small_instances_match_exhaustive_search(self):
        for gain in (0, 1, 4, 5, 12):
            for loss in (0, 1, 4, 6):
                for budget in (0, 2, 6, 20):
                    config = teaching(str(budget), str(gain), str(loss))
                    state = initial_state(config)
                    result = bilateral_nash(config, state, 'A', 'B')
                    best, feasible, strict = exhaustive(config, state)
                    with self.subTest(gain=gain, loss=loss, budget=budget):
                        self.assertEqual(Decimal(result['max_product']), best)
                        self.assertEqual(result['feasible_quantities'] > 0, feasible > 0)
                        self.assertEqual(result['has_strict_welfare_improvement'], strict)

    def test_integer_price_tie_and_zero_product_positive_welfare(self):
        config = teaching(gain='5', loss='0')
        result = bilateral_nash(config, initial_state(config), 'A', 'B')
        self.assertEqual(result['tie_count'], 2)
        self.assertEqual({row['comp'] for row in result['ties']}, {'2', '3'})
        self.assertEqual(result['best']['comp'], '2')
        config = teaching(budget='4')
        result = bilateral_nash(config, initial_state(config), 'A', 'B')
        self.assertEqual(Decimal(result['max_product']), 0)
        self.assertTrue(result['degenerate'])
        self.assertTrue(result['has_only_one_side_strict_case'])
        self.assertTrue(result['has_strict_welfare_improvement'])
        self.assertEqual(result['best']['delta_welfare'], '8')

    def test_multiple_quantities_and_both_directions_match_enumeration(self):
        config = teaching()
        config['resource']['total_supply'] = 3
        config['agents'][0].update(d=3, m=2, initial_quota=1)
        config['agents'][1].update(d=3, m=1, initial_quota=2)
        config = normalize(config)
        state = initial_state(config)
        result = bilateral_nash(config, state, 'A', 'B')
        best, feasible, strict = exhaustive(config, state)
        self.assertEqual(Decimal(result['max_product']), best)
        self.assertEqual(result['has_strict_welfare_improvement'], strict)
        self.assertEqual(result['coverage']['total_quantities'], 3)

    def test_fractional_grid_and_no_grid_point(self):
        config = teaching(gain='1.03', loss='0.00', precision=2)
        result = bilateral_nash(config, initial_state(config), 'A', 'B')
        self.assertEqual({row['comp'] for row in result['ties']}, {'0.51', '0.52'})
        self.assertEqual(Decimal(result['max_product']), exhaustive(config, initial_state(config))[0])
        # A lower-level malformed-precision input still cannot invent a grid point.
        config['money']['precision'] = 0
        config['agents'][0].update(a='0.7', B='0.7')
        config['agents'][1]['a'] = '0.2'
        # agent_metrics deliberately formats declared precision, so normalized
        # scenario inputs cannot contain sub-grid valuations. Test grid helpers
        # via a mock full-information interval independently of that formatting.
        from unittest.mock import patch
        with patch('nego_v2.references._terms', return_value=(Decimal('.7'), Decimal('.2'), Decimal('.2'), Decimal('.7'),
                   Decimal(1), Decimal(0), Decimal(1))):
            result = bilateral_nash(config, initial_state(config), 'A', 'B')
        self.assertEqual(result['status'], 'infeasible_positive_trade')

    def test_partial_scan_is_not_global_stability(self):
        config = preset('synthetic', 5)
        state = initial_state(config)
        before = deepcopy(state)
        partial = remaining_opportunities(config, state, max_pairs=1)
        self.assertFalse(partial['complete'])
        self.assertTrue(partial['has_more'])
        self.assertEqual(partial['coverage']['total_pairs'], 10)
        self.assertNotEqual(partial['status'], 'no_bilateral_strict_improvement')
        full = remaining_opportunities(config, state)
        self.assertTrue(full['complete'])
        self.assertEqual(full['coverage']['scanned_pairs'], 10)
        self.assertEqual(state, before)
        truncated = bilateral_nash(config, state, 'A', 'B', max_quantities=1)
        self.assertFalse(truncated['complete'])
        self.assertEqual(truncated['status'], 'partial')

    def test_infeasible_and_only_one_side_gain_are_distinct(self):
        config = teaching(budget='2')
        result = bilateral_nash(config, initial_state(config), 'A', 'B')
        self.assertEqual(result['status'], 'infeasible_positive_trade')
        self.assertEqual(result['best']['action'], 'no_trade')
        self.assertFalse(result['has_strict_welfare_improvement'])
        config = teaching(budget='4')
        scan = remaining_opportunities(config, initial_state(config))
        self.assertEqual(scan['status'], 'opportunities_found')
        self.assertEqual(scan['improving_pair_count'], 1)


if __name__ == '__main__':
    unittest.main()
