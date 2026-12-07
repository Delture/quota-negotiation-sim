"""G1.1 private candidate and concession contracts; no network or disk writes."""
from copy import deepcopy
from decimal import Decimal
import json
import unittest

from nego_v2.concession import candidates, concession_price, hybrid_decide, own_interval, rule_decide
from nego_v2.engine_v2 import advance
from nego_v2.evaluation import initial_state
from nego_v2.policies import agent_view, own_effect, rule_action
from nego_v2.scenario import preset


class CandidateTests(unittest.TestCase):
    def test_opponent_private_parameters_cannot_change_candidates(self):
        config = preset('synthetic', 2)
        state = initial_state(config)
        changed = deepcopy(config)
        changed['agents'][1].update(d=500, m=400, B='999999', a='100', b='99', h='50')
        original_view = agent_view(config, state, 'A')
        changed_view = agent_view(changed, state, 'A')
        self.assertEqual(original_view, changed_view)
        self.assertEqual(candidates(original_view), candidates(changed_view))

    def test_all_candidate_terms_are_own_feasible_and_grid_exact(self):
        for count in (2, 5, 8, 100):
            config = preset('synthetic', count)
            state = initial_state(config)
            for agent in config['agents'][:8]:
                view = agent_view(config, state, agent['id'])
                bundle = candidates(view)
                self.assertLessEqual(len(bundle['candidates']), 64)
                self.assertLessEqual(len(bundle['coverage']['partners_considered']), 4)
                self.assertEqual(bundle, candidates(view))
                for candidate in bundle['candidates']:
                    action = candidate['action']
                    if action['action'] in ('offer', 'counter'):
                        ok, after = own_effect(view, action['direction'], action['qty'], action['comp'])
                        self.assertTrue(ok)
                        self.assertGreaterEqual(Decimal(after['utility']), Decimal(view['private']['utility']))
                        self.assertEqual(Decimal(action['comp']).quantize(Decimal('.01')), Decimal(action['comp']))

    def test_fixed_three_concession_shapes_and_directional_rounding(self):
        buy = {'direction': 'buy', 'minimum': '0', 'maximum': '16'}
        sell = {'direction': 'sell', 'minimum': '4', 'maximum': '20'}
        expected_buy = {'0.5': '4.75', '1': '7.00', '2': '10.00'}
        expected_sell = {'0.5': '15.25', '1': '13.00', '2': '10.00'}
        for beta in expected_buy:
            self.assertEqual(concession_price(buy, 1, beta)['comp'], expected_buy[beta])
            self.assertEqual(concession_price(sell, 1, beta)['comp'], expected_sell[beta])
        self.assertEqual(concession_price(buy, 4)['comp'], '16.00')
        self.assertEqual(concession_price(sell, 4)['comp'], '4.00')
        self.assertEqual(concession_price(buy, 1, '0.5', previous_z='.5')['comp'], '10.00')
        self.assertEqual(concession_price({'direction': 'buy', 'minimum': '0', 'maximum': '.03'}, 0)['comp'], '0.00')
        self.assertEqual(concession_price({'direction': 'sell', 'minimum': '0', 'maximum': '.03'}, 0)['comp'], '0.03')

    def test_seller_budget_floor_and_public_quota_constraint(self):
        config = preset('synthetic', 2)
        view = agent_view(config, initial_state(config), 'A')
        self.assertIsNone(own_interval(view, 'buy', 11, 'B'))
        self.assertIsNone(own_interval(view, 'sell', 11, 'B'))
        self.assertIsNone(own_interval(view, 'buy', 0, 'B'))
        view['private']['B'] = view['private']['bill']
        self.assertIsNone(own_interval(view, 'buy', 1, 'B'))

    def test_hybrid_selection_is_exact_and_failures_never_fallback(self):
        config = preset('synthetic', 2)
        bundle = candidates(agent_view(config, initial_state(config), 'A'))
        choice = next(c for c in bundle['candidates'] if c['action']['action'] == 'offer')
        action, memory, audit = hybrid_decide(json.dumps({'candidate_id': choice['candidate_id'],
                                                         'beta': choice['beta'], 'reason': '公开解释'}), bundle)
        self.assertEqual(action, {**choice['action'], 'reason': '公开解释'})
        self.assertEqual(memory, bundle['memory_by_candidate'][choice['candidate_id']])
        self.assertFalse(audit['fallback'])
        for invalid in ({'candidate_id': 'missing'}, {'candidate_id': choice['candidate_id'], 'comp': '0'},
                        {'candidate_id': choice['candidate_id'], 'beta': '3'}, {'candidate_id': choice['candidate_id'], 'reason': []}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                hybrid_decide(invalid, bundle)

    def test_only_selected_candidate_advances_chain_clock_and_no_input_mutation(self):
        config = preset('synthetic', 2)
        state = initial_state(config)
        memory = None
        action, memory, audit = rule_decide(agent_view(config, state, 'A'), memory)
        self.assertEqual(action['action'], 'offer')
        original = deepcopy(memory)
        state, _ = advance(config, state, {'A': action})
        bundle = candidates(agent_view(config, state, 'A'), memory)
        self.assertEqual(memory, original)
        self.assertEqual(bundle['next_memory']['pending'], [])
        self.assertEqual(next(iter(bundle['next_memory']['chains'].values()))['k'], 1)
        waiting = next(c for c in bundle['candidates'] if c['action']['action'] == 'pass')
        _, next_memory, _ = hybrid_decide({'candidate_id': waiting['candidate_id']}, bundle)
        self.assertEqual(next_memory, bundle['next_memory'])

    def test_rule_determinism_rollback_and_chain_acceptance(self):
        config = preset('synthetic', 2)
        outputs = []
        for repeat in range(2):
            state, memories, trajectory = initial_state(config), {}, []
            for cycle in range(10):
                actions, next_memories = {}, {}
                for agent in config['agents']:
                    aid = agent['id']
                    old = deepcopy(memories.get(aid))
                    action, nxt, audit = rule_decide(agent_view(config, state, aid), old)
                    retry = rule_decide(agent_view(config, state, aid), memories.get(aid))
                    self.assertEqual((action, nxt, audit), retry)
                    actions[aid], next_memories[aid] = action, nxt
                state, events = advance(config, state, actions)
                memories = next_memories
                trajectory.append((state, events))
            outputs.append(trajectory)
        self.assertEqual(outputs[0], outputs[1])
        # No forced deal is required; the invariant and reproducible action path are.
        self.assertEqual(len(outputs[0]), 10)

    def test_simultaneous_openings_bind_only_own_negotiation_clock(self):
        config = preset('synthetic', 2)
        state = initial_state(config)
        action_a, memory_a, _ = rule_decide(agent_view(config, state, 'A'))
        action_b, _, _ = rule_decide(agent_view(config, state, 'B'))
        state, _ = advance(config, state, {'A': action_a, 'B': action_b}, order=['B', 'A'])
        own = next(o for o in state['offers'].values() if o['from_id'] == 'A')
        other = next(o for o in state['offers'].values() if o['from_id'] == 'B')
        bundle = candidates(agent_view(config, state, 'A'), memory_a)
        self.assertEqual(bundle['next_memory']['chains'][own['negotiation_id']]['k'], 1)
        self.assertNotIn(other['negotiation_id'], bundle['next_memory']['chains'])

    def test_old_rule_callable_remains_independent(self):
        config = preset('synthetic', 2)
        view = agent_view(config, initial_state(config), 'A')
        old = rule_action(view)
        rule_decide(view)
        self.assertEqual(rule_action(view), old)

    def test_pruning_closed_chain_memory_preserves_twenty_cycle_actions_and_audits(self):
        """Pre-optimization equivalence oracle: old memory vs proposed projection."""
        from g11_fixtures import scenario_case
        removed = 0
        for count in (2, 5, 8):
            for limited in (False, True):
                config = scenario_case(count, limited)
                state, memories = initial_state(config), {}
                for cycle in range(20):
                    actions, updated = {}, {}
                    for agent in config['agents']:
                        aid = agent['id']
                        view = agent_view(config, state, aid)
                        memory = memories.get(aid)
                        projected = deepcopy(memory)
                        if projected:
                            active = {o['negotiation_id'] for o in view['inbox'] + view['outbox']}
                            removed += sum(key not in active for key in projected['chains'])
                            projected['chains'] = {key: value for key, value in projected['chains'].items() if key in active}
                        old_action, nxt, old_audit = rule_decide(view, memory)
                        new_action, _, new_audit = rule_decide(view, projected)
                        self.assertEqual((old_action, old_audit), (new_action, new_audit), (count, limited, cycle, aid))
                        actions[aid], updated[aid] = old_action, nxt
                    state, _ = advance(config, state, actions)
                    memories = updated
        self.assertGreater(removed, 0)


if __name__ == '__main__':
    unittest.main()
