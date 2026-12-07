"""Three-condition controls and complete-run metrics, not superiority tests."""
from copy import deepcopy
from decimal import Decimal
import json
import unittest

from nego_v2.comparison import prepare, instance_identity, summary, report, welfare_reference
from nego_v2.concession import candidates, hybrid_context
from nego_v2.engine_v2 import advance
from nego_v2.evaluation import initial_state, metrics
from nego_v2.policies import agent_view
from nego_v2.scenario import preset
from g11_fixtures import matrix_plan, scenario_case, fake_decision


class ComparisonTests(unittest.TestCase):
    def test_prepare_is_pure_and_preserves_identical_economic_controls(self):
        original = preset('synthetic', 5)
        before = deepcopy(original)
        plan = prepare(original, 'fixture-reference', 3, 10, 1)
        self.assertEqual(original, before)
        self.assertFalse(plan['auto_started'])
        self.assertEqual([r['kind'] for r in plan['conditions']], ['rule_concession', 'hybrid', 'model'])
        identities = {instance_identity(r['scenario']) for r in plan['conditions']}
        self.assertEqual(identities, {plan['controls']['instance_hash']})
        for row in plan['conditions']:
            self.assertEqual(row['scenario']['run']['cycle_limit'], 10)
            self.assertEqual(row['scenario']['run']['order_offset'], 1)
            if row['requires_connection']:
                self.assertEqual(row['scenario']['agents'][0]['policy']['connection_version'], 3)
            else:
                self.assertNotIn('connection_id', row['scenario']['agents'][0]['policy'])
        self.assertEqual([c['ready'] for c in prepare(original)['conditions']], [True, False, False])

    def test_matrix_has_36_legal_fixed_distinct_conditions(self):
        plan = matrix_plan('fake-fixture', 1)
        self.assertEqual(len(plan), 36)
        self.assertEqual(len({p['condition_id'] for p in plan}), 36)
        self.assertEqual({len(p['scenario']['agents']) for p in plan}, {2, 5, 8})
        self.assertEqual({p['scenario']['run']['order_offset'] for p in plan}, {0, 1})
        self.assertEqual({p['scenario']['run']['cycle_limit'] for p in plan}, {10})
        self.assertEqual({p['scenario']['run']['retries'] for p in plan}, {0})

    def test_fixture_hybrid_selects_actual_candidate_and_model_outputs_protocol_action(self):
        config = scenario_case(2)
        view = agent_view(config, initial_state(config), 'A')
        bundle = candidates(view)
        body = {'messages': [{'role': 'user', 'content': json.dumps({'view': view, 'candidate_set': hybrid_context(bundle)})}]}
        selected = fake_decision(body)
        self.assertIn(selected['candidate_id'], {c['candidate_id'] for c in bundle['candidates']})
        body['messages'][0]['content'] = json.dumps({'view': view})
        action = fake_decision(body)
        self.assertIn(action['action'], ('offer', 'counter', 'accept', 'reject', 'pass'))
        self.assertNotIn('candidate_id', action)

    def test_metrics_zero_calls_no_deals_and_failed_runs_keep_denominator(self):
        config = prepare(scenario_case(2))['conditions'][0]['scenario']
        state, events = advance(config, initial_state(config), {})
        for seq, event in enumerate(events, 1):
            event['seq'] = seq
        data = {'session': {'id': 'actual-fixture-id', 'config': config, 'state': state, 'metrics': metrics(config, state),
                            'status': 'failed', 'reason': 'intentional fixture failure'}, 'events': events, 'attempts': []}
        row = summary(data, 'condition-1')
        self.assertEqual(row['trade_count'], 0)
        self.assertEqual(row['decision_opportunities'], 2)
        self.assertEqual(row['costs']['coverage'], 'no_calls')
        self.assertEqual(row['costs']['zero_calls_amount'], '0')
        self.assertEqual(Decimal(row['welfare_gain']), 0)
        self.assertEqual(row['status'], 'failed')
        result = report([row], 3)
        self.assertEqual((result['expected_runs'], result['complete_observation_runs'], result['incomplete_or_failed_runs'], result['missing_runs']), (3, 0, 1, 2))

    def test_unknown_tokens_costs_and_multi_currency_are_not_zero(self):
        config = scenario_case(2)
        state = initial_state(config)
        attempts = [{'call_attempt_id': 'unknown', 'owner_kind': 'negotiation', 'owner_id': 'A', 'result': 'failed',
                     'cost_status': 'unknown', 'amount': None},
                    {'call_attempt_id': 'usd', 'owner_kind': 'negotiation', 'owner_id': 'A', 'result': 'success',
                     'cost_status': 'estimated', 'amount': '.2', 'currency': 'USD', 'input_tokens': 20},
                    {'call_attempt_id': 'cny', 'owner_kind': 'negotiation', 'owner_id': 'B', 'result': 'success',
                     'cost_status': 'confirmed', 'amount': '3', 'currency': 'CNY', 'input_tokens': 10}]
        row = summary({'session': {'id': 'actual-fixture', 'config': config, 'state': state, 'metrics': metrics(config, state),
                                  'status': 'created'}, 'events': [], 'attempts': attempts})
        self.assertEqual(row['costs']['unknown_attempts'], 1)
        self.assertEqual(set(row['costs']['currencies']), {'USD', 'CNY'})
        self.assertEqual(row['tokens']['input_tokens'], {'known_sum': 30, 'unknown_attempts': 1})
        self.assertIsNone(row['invalid_action_rate'])

    def test_protocol_invalid_actions_have_explicit_codes_and_unique_action_denominator(self):
        config = prepare(scenario_case(2))['conditions'][0]['scenario']
        state, _ = advance(config, initial_state(config), {})
        events = [{'seq': index, 'type': 'blocked', 'action_id': action, 'payload': {'code': code}}
                  for index, (action, code) in enumerate([
                      ('A:1', 'counter_direction_reversal'), ('A:1', 'chain_message_limit'),
                      ('B:1', 'chain_message_limit'), ('expired:1', 'offer_expired'),
                      ('timeout:1', 'request_timeout')], 1)]
        data = {'session': {'id': 'protocol-statistics-fixture', 'config': config, 'state': state,
                           'metrics': metrics(config, state), 'status': 'failed'}, 'events': events, 'attempts': []}
        row = summary(data)
        self.assertEqual(row['invalid_action_count'], 2)
        self.assertEqual(row['invalid_action_rate'], '1')
        self.assertEqual(row['decision_opportunities'], 2)
        self.assertEqual(row['invalid_action_counts_by_code'], {'chain_message_limit': 1, 'counter_direction_reversal': 1})
        self.assertIn('chain_message_limit', row['invalid_action_codes'])
        self.assertIn('counter_direction_reversal', row['invalid_action_codes'])
        self.assertNotIn('offer_expired', row['invalid_action_codes'])
        self.assertNotIn('request_timeout', row['invalid_action_codes'])


if __name__ == '__main__':
    unittest.main()
