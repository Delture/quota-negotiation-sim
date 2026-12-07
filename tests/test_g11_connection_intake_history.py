"""Used intake connections cannot be deleted as though they were unused."""
import unittest

from nego_v2.runtime_paths import RuntimePaths
from nego_v2.scenario import preset
import test_v2_http
from test_v2_intake_model import fake_gateway, response


class IntakeConnectionHistoryHTTP(unittest.TestCase):
    stop_server = test_v2_http.HTTPContracts.stop_server
    request = test_v2_http.HTTPContracts.request
    ok = test_v2_http.HTTPContracts.ok

    def setUp(self):
        RuntimePaths.create(runtime='data/g1.1-tests/intake-connection-history').activate()
        test_v2_http.HTTPContracts.setUp(self)

    def test_current_and_previous_intake_bindings_block_delete_without_request(self):
        with fake_gateway([(200, response({'summary': '真实来源仍需确认', 'questions': ['请确认预算口径。']}), 0)]) as (settings, requests, _):
            first = self.ok('/api/v2/connections', {**settings, 'name': '访谈原连接'})['connection_id']
            second = self.ok('/api/v2/connections', {**settings, 'name': '访谈新连接'})['connection_id']
            unused = self.ok('/api/v2/connections', {**settings, 'name': '未使用连接'})['connection_id']
            draft = self.ok('/api/v2/intakes', {'candidate': preset(count=2)})
            endpoint = '/api/v2/intakes/' + draft['intake_id']
            for cid in (first, second):
                draft = self.ok(endpoint + '/extract', {'text': '使用当前配额模型，请保留所有待确认假设。',
                                'connection_id': cid, 'connection_version': 1})
                self.assertEqual(draft['connection_binding']['connection_id'], cid)
                self.assertIsNone(draft['last_error'])
            self.assertEqual(len(requests), 2)
            for cid in (first, second):
                status, body, _ = self.request('/api/v2/connections/' + cid + '/delete', {})
                self.assertEqual(status, 409)
                self.assertIn('访谈', body['error'])
                self.assertEqual(self.ok('/api/v2/connections/' + cid)['connection_id'], cid)
            self.assertEqual(self.ok(endpoint)['connection_binding_history'], draft['connection_binding_history'])
            self.assertEqual(self.ok('/api/v2/connections/' + unused + '/delete', {})['deleted'], True)
            disabled = self.ok('/api/v2/connections/' + first + '/disable', {})
            self.assertTrue(disabled['disabled'])
            self.assertEqual(len(requests), 2, 'Management actions must not send HTTP')


if __name__ == '__main__':
    unittest.main()
