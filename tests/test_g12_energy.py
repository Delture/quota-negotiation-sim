"""Electricity model acceptance; independent Decimal oracle, no network or IO."""
from copy import deepcopy
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import json
import unittest

from nego_v2 import electricity
from nego_v2.scenario import normalize, preset, preview, import_csv, ValidationError
from nego_v2.evaluation import initial_state, metrics, evaluate_trade, assert_invariants
from nego_v2.engine_v2 import advance
from nego_v2.policies import agent_view, own_effect, parse_action
from nego_v2.concession import candidates, rule_decide, hybrid_decide
from nego_v2.references import bilateral_nash

D = Decimal


def independent(config, aid, ticks, paid='0', received='0'):
    """Only external fields; no app valuation, aliases, or conversion helpers."""
    agent = next(a for a in config['agents'] if a['id'] == aid)
    e = D(str(ticks)) * D(config['resource']['quantity_quantum'])
    target = D(agent['target_energy'])
    value = D(agent['value_before_target_per_kwh']) * min(e, target)
    value += D(agent['value_after_target_per_kwh']) * max(e - target, D(0))
    value -= D(agent['shortfall_penalty_per_kwh']) * max(target - e, D(0))
    base = D(config['money']['base_price_per_kwh']) * e
    bill = base + D(paid) - D(received)
    return dict(energy=e, base_charge=base, bill=bill, utility=value - bill)


class EnergyContractTests(unittest.TestCase):
    def test_normalize_roundtrip_and_old_model_unchanged(self):
        for count in (2, 8, 100):
            config = preset('electricity', count)
            self.assertEqual(normalize(config), config)
            self.assertEqual(normalize(electricity.external(config)), config)
            self.assertTrue(assert_invariants(config, initial_state(config)))
        old = preset('cut_85')
        self.assertEqual(metrics(old, initial_state(old))['summary']['welfare'], '463.00')
        self.assertEqual(old['resource']['unit'], '配额单位')
        self.assertEqual(old['money']['unit'], '模型积分')

    def test_twelve_point_five_kwh_trade_matches_independent_decimal(self):
        raw = electricity.external(preset('electricity'))
        raw['agents'][0].update(initial_energy='5.0', target_energy='20.0')
        raw['agents'][1].update(initial_energy='20.0')
        raw['resource']['total_supply'] = '25.0'
        raw['money']['base_price_per_kwh'] = '0.63791'
        raw['agents'][0]['value_before_target_per_kwh'] = '5.12345'
        config = normalize(raw)
        state = initial_state(config)
        initial = deepcopy(state)
        terms = dict(buyer_id='A', seller_id='B', qty=125, comp='1.25')
        check = evaluate_trade(config, state, terms)
        self.assertTrue(check['ok'], check)
        self.assertEqual(check['quantity_kwh'], '12.5')
        self.assertEqual(D(check['unit_price_per_kwh']), D('.10'))
        self.assertEqual(state, initial)
        for aid, row in check['after'].items():
            oracle = independent(config, aid, row['quota'], row['comp_paid'], row['comp_received'])
            for key in ('base_charge', 'bill', 'utility'):
                self.assertEqual(D(row[key]), oracle[key])
        self.assertTrue(all(check['checks'].values()))
        physical_terms = dict(buyer_id='A', seller_id='B', quantity_kwh='12.5', comp='1.25')
        self.assertEqual(evaluate_trade(config, state, physical_terms), check)

    def test_invalid_inputs_report_field_and_original(self):
        cases = [(lambda c: c['agents'][0].update(initial_energy='10.01'), 'quantity_off_grid'),
                 (lambda c: c['agents'][0].update(initial_energy='1.0'), 'initial_hard_boundary'),
                 (lambda c: c['agents'][0].update(budget_cny='5.99'), 'initial_budget_exceeded'),
                 (lambda c: c['agents'][0].update(initial_energy=10), 'invalid_number'),
                 (lambda c: c['agents'][0].update(max_energy='-1'), 'invalid_number'),
                 (lambda c: c['agents'][1].update(id='A'), 'duplicate_id'),
                 (lambda c: c['resource'].update(total_supply='19.9'), 'supply_mismatch'),
                 (lambda c: c['resource'].update(unit='kW'), 'invalid_unit'),
                 (lambda c: c['resource'].update(delivery_end=c['resource']['delivery_start']), 'invalid_delivery_window'),
                 (lambda c: c['resource'].update(delivery_start='2026-12-07T09:00:00+00:00'), 'invalid_delivery_window'),
                 (lambda c: c['resource'].update(delivery_start='2026-12-07T09:00:00.0000001+08:00'), 'invalid_delivery_window'),
                 (lambda c: c['agents'][0].update(budget_cny='NaN'), 'invalid_number')]
        for mutate, expected in cases:
            raw = electricity.external(preset('electricity'))
            mutate(raw)
            before = deepcopy(raw)
            with self.subTest(code=expected), self.assertRaises(ValidationError) as failed:
                normalize(raw)
            self.assertIn(expected, [e['code'] for e in failed.exception.errors])
            self.assertEqual(raw, before)

    def test_granularity_values_and_money_precision_do_not_mix(self):
        for quantum in ('0.01', '0.25', '1.0'):
            raw = electricity.external(preset('electricity'))
            raw['resource']['quantity_quantum'] = quantum
            config = normalize(raw)
            self.assertEqual(D(electricity.energy(config, config['agents'][0]['initial_quota'])), D('10'))
            self.assertEqual(D(config['money']['base_fee']), D('.60') * D(quantum))
        raw = electricity.external(preset('electricity'))
        raw['agents'][1].update(target_energy='0.0', hard_min_energy='0.0', value_before_target_per_kwh='0.6001', value_after_target_per_kwh='0.6001')
        config = normalize(raw)
        result = evaluate_trade(config, initial_state(config), dict(buyer_id='A', seller_id='B', qty=1, comp='0.00'))
        self.assertFalse(result['ok'])
        self.assertEqual(D(result['delta_utility']['B']), D('-0.00001'))
        self.assertIn('utility_decrease', [x['code'] for x in result['violations']])

    def test_large_rate_quantum_products_keep_all_input_digits(self):
        raw = electricity.external(preset('electricity'))
        raw['resource'].update(quantity_quantum='999999.999999', total_supply='999999999999.000000', public_pool='0')
        raw['money'].update(base_price_per_kwh='0', max_compensation_per_kwh='0')
        for agent in raw['agents']:
            agent.update(initial_energy='499999999999.500000', hard_min_energy='0', target_energy='999999999999.000000',
                         max_energy='999999999999.000000', budget_cny='0', value_before_target_per_kwh='999999999999.99999999',
                         value_after_target_per_kwh='0', shortfall_penalty_per_kwh='0')
        config = normalize(raw)
        self.assertEqual(config['agents'][0]['a'], '999999999998999999.99000000000001')
        state = initial_state(config)
        with localcontext() as ctx:
            ctx.prec = 80
            oracle = D(raw['agents'][0]['value_before_target_per_kwh']) * D(raw['agents'][0]['initial_energy'])
        self.assertEqual(D(metrics(config, state)['agents']['A']['utility']), oracle)
        checked = evaluate_trade(config, state, dict(buyer_id='A', seller_id='B', qty=1, comp='0.00'))
        self.assertEqual(D(checked['delta_utility']['B']), D(config['agents'][0]['a']).copy_negate())
        self.assertFalse(checked['ok'])

    def test_hard_floor_ceiling_budget_pool_and_negative_bill(self):
        raw = electricity.external(preset('electricity'))
        raw['resource'].update(total_supply='22.5', public_pool='2.5')
        config = normalize(raw)
        state = initial_state(config)
        check = evaluate_trade(config, state, dict(buyer_id='A', seller_id='B', qty=81, comp='20.00'))
        self.assertIn('hard_minimum_violated', [v['code'] for v in check['violations']])
        check = evaluate_trade(config, state, dict(buyer_id='A', seller_id='B', qty=151, comp='20.00'))
        self.assertIn('quota_exceeds_demand', [v['code'] for v in check['violations']])
        check = evaluate_trade(config, state, dict(buyer_id='A', seller_id='B', qty=80, comp='20.00'))
        self.assertTrue(check['ok'])
        self.assertLess(D(check['after']['B']['bill']), 0)
        self.assertEqual(check['after']['B']['bill_label'], '预计净收入')
        state['accounts'].update(check['accounts_after'])
        self.assertTrue(assert_invariants(config, state))
        self.assertEqual(metrics(config, state)['summary']['public_pool_kwh'], '2.5')
        self.assertEqual(metrics(config, state)['summary']['allocated_energy_kwh'], '20.0')
        constrained = electricity.external(preset('electricity'))
        constrained['agents'][0]['budget_cny'] = '6.00'
        constrained = normalize(constrained)
        budget = evaluate_trade(constrained, initial_state(constrained), dict(buyer_id='A', seller_id='B', qty=1, comp='0.00'))
        self.assertIn('budget_exceeded', [v['code'] for v in budget['violations']])

    def test_physical_model_action_and_duplicate_accept(self):
        config = preset('electricity')
        action = parse_action(json.dumps(dict(action='offer', to_id='B', direction='buy', quantity_kwh='5.0', comp='5.00')))
        state, events = advance(config, initial_state(config), {'A': action})
        offer = next(e for e in events if e['type'] == 'offer')['payload']
        self.assertEqual((offer['qty'], offer['quantity_kwh']), (50, '5.0'))
        self.assertEqual(state['trade_count'], 0)
        state, events = advance(config, state, {'B': {'action': 'accept', 'offer_id': offer['offer_id']}})
        self.assertEqual(state['trade_count'], 1)
        trade = next(e for e in events if e['type'] == 'trade')['payload']
        self.assertTrue(all(trade['checks'].values()))
        state2, events2 = advance(config, state, {'B': {'action': 'accept', 'offer_id': offer['offer_id']}})
        self.assertEqual(state2['accounts'], state['accounts'])
        self.assertEqual(state2['trade_count'], 1)
        self.assertTrue(any(e['type'] == 'blocked' for e in events2))
        for physical in ('1.01', 2.0, '-1', 'nan'):
            bad = dict(action='offer', to_id='B', direction='buy', quantity_kwh=physical, comp='0.00')
            failed, bad_events = advance(config, initial_state(config), {'A': bad})
            self.assertEqual(failed['trade_count'], 0)
            self.assertFalse(failed['offers'])
            self.assertTrue(any(e['type'] == 'blocked' for e in bad_events))
        huge, huge_events = advance(config, initial_state(config), {'A': dict(action='offer', to_id='B', direction='buy', qty=1000001, comp='0.00')})
        self.assertFalse(huge['offers'])
        self.assertTrue(any(e['payload'].get('code') == 'quantity_off_grid' for e in huge_events))

    def test_candidates_preserve_own_hard_floor_and_private_boundary(self):
        config = preset('electricity')
        state = initial_state(config)
        for aid in ('A', 'B'):
            view = agent_view(config, state, aid)
            for choice in candidates(view)['candidates']:
                action = choice['action']
                if action['action'] not in ('offer', 'counter'):
                    continue
                ok, after = own_effect(view, action['direction'], action['qty'], action['comp'])
                self.assertTrue(ok)
                self.assertGreaterEqual(after['quota'], view['private']['hard_min_quota'])
                self.assertEqual(D(action['comp']).quantize(D('.01')), D(action['comp']))
        changed = deepcopy(config)
        changed['agents'][1].update(hard_min_quota=99, hard_min_energy='9.9', B='900.00', budget_cny='900.00')
        self.assertEqual(agent_view(config, state, 'A'), agent_view(changed, state, 'A'))

    def test_simultaneous_accepts_recheck_latest_hard_floor(self):
        config = preset('electricity', 3)
        config['run']['offer_ttl'] = 4
        state, events = advance(config, initial_state(config), {'B': dict(action='offer', to_id='A', direction='sell', qty=50, comp='5.00')})
        first = next(e['offer_id'] for e in events if e['type'] == 'offer')
        state, events = advance(config, state, {'B': dict(action='offer', to_id='C', direction='sell', qty=50, comp='5.00')})
        second = next(e['offer_id'] for e in events if e['type'] == 'offer')
        state, events = advance(config, state, {'A': dict(action='accept', offer_id=first), 'C': dict(action='accept', offer_id=second)})
        self.assertEqual(state['trade_count'], 1)
        self.assertEqual(state['accounts']['B']['quota'], 50)
        self.assertEqual(len([e for e in events if e['type'] == 'accepted']), 2)
        blocked = next(e for e in events if e['type'] == 'blocked')
        self.assertEqual(blocked['payload']['code'], 'hard_minimum_violated')
        self.assertTrue(assert_invariants(config, state))

    def test_csv_template_lossless_and_line_specific_failure(self):
        config = preset('electricity')
        config['agents'][0]['policy'].update(beta='2', settings={'plan_length': 7})
        text = electricity.export_csv(config)
        imported = import_csv(text, config)
        self.assertEqual(imported['agents'], config['agents'])
        self.assertEqual(imported['sources'][-1]['conversion'], 'decimal_strings_exact_no_rounding')
        with self.assertRaises(ValidationError) as failed:
            import_csv(text.replace('10.0,2.0', '10.01,2.0', 1), config)
        self.assertEqual(failed.exception.errors[0]['line'], 2)
        self.assertEqual(preview(config)['allocated_energy_kwh'], '20.0')

    def test_independent_finite_nash_enumeration_and_partial_label(self):
        raw = electricity.external(preset('electricity'))
        raw['resource']['quantity_quantum'] = '1'
        raw['money']['max_compensation_per_kwh'] = '1.00'
        config = normalize(raw)
        state = initial_state(config)
        best = D(0)
        agents = {a['id']: a for a in config['agents']}
        for buyer, seller in (('A', 'B'), ('B', 'A')):
            for qty in range(1, 9):
                b0 = independent(config, buyer, 10)
                s0 = independent(config, seller, 10)
                for cents in range(qty * 100 + 1):
                    comp = D(cents) / 100
                    b = independent(config, buyer, 10 + qty, comp, 0)
                    s = independent(config, seller, 10 - qty, 0, comp)
                    db, ds = b['utility'] - b0['utility'], s['utility'] - s0['utility']
                    if db >= 0 and ds >= 0 and b['bill'] <= D(agents[buyer]['budget_cny']) and s['bill'] <= D(agents[seller]['budget_cny']):
                        best = max(best, db * ds)
        result = bilateral_nash(config, state, 'A', 'B')
        self.assertTrue(result['complete'])
        self.assertEqual(D(result['max_product']), best)
        partial = bilateral_nash(config, state, 'A', 'B', max_quantities=2)
        self.assertFalse(partial['complete'])
        self.assertEqual(partial['status'], 'partial')

    def test_rule_and_hybrid_finite_run_use_same_ledger_gate(self):
        config = preset('electricity')
        for hybrid in (False, True):
            state, memory = initial_state(config), {}
            for _ in range(12):
                actions = {}
                for aid in ('A', 'B'):
                    view = agent_view(config, state, aid)
                    action, nxt, audit = rule_decide(view, memory.get(aid))
                    if hybrid:
                        action, nxt, audit = hybrid_decide({'candidate_id': audit['candidate_id']}, candidates(view, memory.get(aid)))
                    actions[aid] = action
                    memory[aid] = nxt
                state, events = advance(config, state, actions)
                self.assertTrue(assert_invariants(config, state))
                for event in events:
                    if event['type'] == 'trade':
                        self.assertTrue(all(event['payload']['checks'].values()))


if __name__ == '__main__':
    unittest.main()
