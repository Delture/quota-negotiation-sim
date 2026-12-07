"""Real loopback HTTP integration; never calls a remote or existing model service."""
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import unittest

from nego_v2 import intake
from nego_v2.model_gateway import Gateway, GatewayError, parse_json, summarize_costs
from nego_v2.scenario import preset


def response(content=None, usage=True, cost=None):
    result = {"choices": [{"message": {"content": json.dumps(content or {"action": "pass"}, ensure_ascii=False)}}]}
    if usage:
        result["usage"] = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                           "prompt_tokens_details": {"cached_tokens": 25}}
    if cost is not None:
        result["cost"] = cost
    return result


@contextmanager
def fake_gateway(replies):
    requests, arrived = [], threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            index = len(requests)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
            arrived.set()
            reply = replies[min(index, len(replies) - 1)]
            if callable(reply):
                reply = reply(body)
            status, payload, delay = reply
            if delay:
                time.sleep(delay)
            data = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    listener = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    listener.start()
    try:
        yield {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "model": "fake-model",
               "fake_gateway": True, "max_calls": 20, "timeout_s": 1, "retries": 0}, requests, arrived
    finally:
        server.shutdown()
        listener.join(timeout=2)
        server.server_close()


class GatewayIntegrationTests(unittest.TestCase):
    def call(self, gateway, **kwargs):
        return gateway.request([{"role": "system", "content": "Only a JSON action"},
                                {"role": "user", "content": "my authorized state"}],
                               owner_kind="negotiation", owner_id="C", cycle_attempt_id="cycle-2", **kwargs)

    def test_success_attempt_lifecycle_and_confirmed_cost(self):
        confirmed = {"amount": "0.003", "currency": "USD", "source": "fake-server-ledger", "version": "test-1"}
        with fake_gateway([(200, response(cost=confirmed), 0)]) as (config, requests, _):
            records = []
            parsed, metadata = self.call(Gateway(config), on_attempt=records.append)
        self.assertEqual(parsed, {"action": "pass"})
        self.assertEqual(requests[0]["path"], "/v1/chat/completions")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["call_attempt_id"], records[1]["call_attempt_id"])
        self.assertEqual((records[0]["result"], records[1]["result"]), ("requesting", "success"))
        row = records[-1]
        self.assertEqual((row["owner_kind"], row["agent_id"], row["cycle_attempt_id"]), ("negotiation", "C", "cycle-2"))
        self.assertEqual((row["cost_status"], row["amount"]), ("confirmed", "0.003"))
        self.assertEqual(summarize_costs(records)["attempts"], 1)
        self.assertEqual(metadata["costs"]["currencies"]["USD"]["confirmed"], "0.003")

    def test_estimated_missing_price_missing_usage_and_cache_split(self):
        pricing = {"input_per_million": "2", "output_per_million": "4", "cached_input_per_million": "1",
                   "currency": "USD", "version": "fixture-price-1"}
        for usage, prices, expected, amount, reason in (
                (True, pricing, "estimated", "0.000255", None),
                (True, {}, "unknown", None, "missing_price"),
                (False, pricing, "unknown", None, "missing_usage")):
            with self.subTest(reason=reason), fake_gateway([(200, response(usage=usage), 0)]) as (config, _, _):
                _, data = self.call(Gateway({**config, "pricing": prices}))
            row = data["attempts"][0]
            self.assertEqual((row["cost_status"], row["amount"], row["cost_reason"]), (expected, amount, reason))
        payload = response()
        del payload["usage"]["prompt_tokens_details"]
        with fake_gateway([(200, payload, 0)]) as (config, _, _):
            _, data = self.call(Gateway({**config, "pricing": pricing}))
        self.assertEqual(data["attempts"][0]["cost_reason"], "missing_cache_usage")

    def test_retry_has_separate_attempts_and_failed_charge(self):
        failed = {"error": "busy", "cost": {"amount": "0.01", "currency": "USD", "source": "fake-error-charge"}}
        with fake_gateway([(429, failed, 0), (200, response(usage=False), 0)]) as (config, requests, _):
            records = []
            _, data = self.call(Gateway({**config, "retries": 1}), on_attempt=records.append)
        self.assertEqual(len(requests), 2)
        self.assertEqual(len(records), 4)
        self.assertEqual(len({row["call_attempt_id"] for row in records}), 2)
        self.assertEqual([row["result"] for row in data["attempts"]], ["failed", "success"])
        self.assertEqual(data["attempts"][0]["code"], "rate_limited")
        costs = summarize_costs(records)
        self.assertEqual((costs["attempts"], costs["unknown_attempts"], costs["coverage"]), (2, 1, "partial"))
        self.assertEqual(costs["currencies"]["USD"]["confirmed"], "0.01")

    def test_parse_failure_retains_actual_usage_and_output(self):
        payload = response()
        payload["choices"][0]["message"]["content"] = "not JSON"
        with fake_gateway([(200, payload, 0)]) as (config, requests, _):
            records = []
            with self.assertRaises(GatewayError) as caught:
                self.call(Gateway({**config, "retries": 2}), on_attempt=records.append)
        self.assertEqual(caught.exception.code, "parse_error")
        self.assertEqual(len(requests), 1)
        self.assertEqual(records[-1]["total_tokens"], 120)
        self.assertEqual(records[-1]["actual_output"], "not JSON")
        self.assertEqual(records[-1]["cost_status"], "unknown")

    def test_timeout_and_call_budget_preserve_attempts(self):
        with fake_gateway([(200, response(), 0.2)]) as (config, _, _):
            records = []
            with self.assertRaises(GatewayError) as caught:
                self.call(Gateway({**config, "timeout_s": 0.03, "retries": 1, "max_calls": 1}), on_attempt=records.append)
        self.assertEqual(caught.exception.code, "call_budget_exceeded")
        self.assertEqual(len(caught.exception.attempts), 1)
        self.assertEqual(records[-1]["code"], "request_timeout")
        self.assertIsNone(records[-1]["amount"])

    def test_cancel_after_send_retains_attempt_and_no_late_success(self):
        with fake_gateway([(200, response(), 0.4)]) as (config, requests, arrived):
            cancel, records, failures = threading.Event(), [], []

            def invoke():
                try:
                    self.call(Gateway(config), cancel=cancel, on_attempt=records.append)
                except GatewayError as exc:
                    failures.append(exc)

            worker = threading.Thread(target=invoke)
            worker.start()
            self.assertTrue(arrived.wait(1))
            cancel.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(len(requests), 1)
        self.assertEqual(failures[0].code, "cancelled")
        self.assertEqual(records[-1]["result"], "cancelled")
        self.assertIsNotNone(records[-1]["ended_at"])
        self.assertIsNone(records[-1]["amount"])

    def test_http_auth_failure_is_not_retried(self):
        with fake_gateway([(401, {"error": "unauthorized"}, 0)]) as (config, requests, _):
            with self.assertRaises(GatewayError) as caught:
                self.call(Gateway({**config, "retries": 3}))
        self.assertEqual(caught.exception.code, "http_rejected")
        self.assertEqual(len(requests), 1)

    def test_no_implicit_live_calls_even_when_local_and_input_validation(self):
        for config in (
                {"base_url": "http://127.0.0.1:3425/v1", "model": "existing-real-gateway", "max_calls": 1},
                {"base_url": "https://example.invalid/v1", "model": "remote", "max_calls": 1},
                {"base_url": "https://example.invalid/v1", "model": "remote", "fake_gateway": True},
                {"base_url": "http://127.0.0.1/v1?key=secret", "model": "x", "fake_gateway": True}):
            with self.subTest(config=config), self.assertRaises(GatewayError):
                Gateway(config)
        with fake_gateway([(200, response(), 0)]) as (config, requests, _):
            for bad in ({"timeout_s": float("nan")}, {"extra_headers": {"invalid header": "x"}}, {"api_key": "x\ny"}):
                with self.subTest(bad=bad), self.assertRaises(GatewayError):
                    Gateway({**config, **bad})
            self.assertEqual(requests, [])

    def test_secrets_redacted_in_all_persistable_records(self):
        secret, header_secret = "fixture-secret-api-key", "fixture-header-key"
        payload = response({secret: header_secret, "action": "pass", "reason": secret})
        with fake_gateway([(200, payload, 0)]) as (config, requests, _):
            records = []
            gateway = Gateway({**config, "api_key": secret, "extra_headers": {"X-Private": header_secret}})
            parsed, metadata = self.call(gateway, on_attempt=records.append)
            visible = json.dumps([records, parsed, metadata, gateway.public_config()])
        self.assertEqual(requests[0]["headers"]["Authorization"], "Bearer " + secret)
        self.assertNotIn(secret, visible)
        self.assertNotIn(header_secret, visible)

    def test_bounded_context_exact_input_and_zero_calls_summary(self):
        with fake_gateway([(200, response(), 0)]) as (config, requests, _):
            gateway = Gateway({**config, "context_chars": 1000})
            messages = [{"role": "system", "content": "system"}] + [{"role": "user", "content": str(i) * 500} for i in range(20)]
            _, metadata = gateway.request(messages, owner_kind="intake", owner_id="draft-1")
        row = metadata["attempts"][0]
        self.assertEqual(row["actual_input"], requests[0]["body"]["messages"])
        self.assertLessEqual(sum(len(item["content"]) for item in row["actual_input"]), 1006)
        self.assertEqual(row["intake_id"], "draft-1")
        self.assertIsNone(row["agent_id"])
        self.assertEqual(summarize_costs([])["coverage"], "no_calls")
        self.assertEqual(summarize_costs([])["zero_calls_amount"], "0")


class IntakeTests(unittest.TestCase):
    def draft(self):
        return intake.new_draft(preset("cut_85"), owner="requirements-owner")

    def confirm(self, draft):
        return intake.confirm(draft, draft["revision"], draft["content_hash"], actor="requirements-owner")

    def requirement(self, draft, **kwargs):
        return {"requirement_id": "r1", "kind": "soft_preference", "relation": "production_target",
                "value": 19, "unit": draft["candidate"]["resource"]["unit"], "scope": "C",
                "source_kind": "customer_statement", "source_ref": draft["messages"][-1]["message_id"],
                "mapping_status": "supported", "target_fields": ["agents.C.m"], "visibility": ["C"], **kwargs}

    def test_form_confirmation_equivalence_and_repeated_generation(self):
        original = preset("cut_85")
        draft = self.confirm(intake.revise(self.draft(), {"summary": "采用合成配额场景演练"}, author="requirements-owner"))
        first = intake.generate(draft, draft["revision"], draft["content_hash"])
        second = intake.generate(draft, draft["revision"], draft["content_hash"])
        self.assertEqual(first, second)
        for key in ("agents", "money", "resource", "run", "model_version", "protocol_version"):
            self.assertEqual(first[key], original[key])
        self.assertEqual(first["sources"][-1]["revision"], draft["revision"])
        self.assertEqual(first["sources"][-1]["source_types"], ["proposed_assumption"])
        self.assertNotIn("messages", json.dumps(first["sources"][-1]))

    def test_owner_permissions_stale_confirmation_and_modified_units(self):
        draft = self.confirm(self.draft())
        for function in (lambda: intake.confirm(draft, draft["revision"], draft["content_hash"], actor="outsider"),
                         lambda: intake.revise(draft, {"summary": "stolen"}, author="outsider"),
                         lambda: intake.project(draft, actor="outsider")):
            with self.assertRaises(intake.IntakeError) as caught:
                function()
            self.assertEqual(caught.exception.code, "forbidden")
        candidate = deepcopy(draft["candidate"])
        candidate["resource"]["unit"] = "kWh"
        revised = intake.revise(draft, {"candidate": candidate}, author="requirements-owner")
        self.assertIsNone(revised["confirmation"])
        self.assertEqual(revised["history"][-1]["previous_candidate"], draft["candidate"])
        with self.assertRaises(intake.IntakeError):
            intake.confirm(revised, draft["revision"], draft["content_hash"], actor="requirements-owner")
        with self.assertRaises(intake.IntakeError):
            intake.generate(revised, revised["revision"], revised["content_hash"])

    def test_hard_90_supply_85_and_soft_semantics(self):
        draft = intake.extract(self.draft(), "五家最低配额18，任何情况下不能少", author="requirements-owner")
        rows = [self.requirement(draft, requirement_id="hard-" + aid, kind="hard_constraint", relation="minimum_quota",
                                 value=18, scope=aid) for aid in "ABCDE"]
        draft = intake.revise(draft, {"requirements": rows}, author="requirements-owner")
        conflict = next(row for row in draft["diagnostics"] if row["code"] == "hard_minimum_conflict")
        self.assertEqual((conflict["hard_minimum_total"], conflict["total_supply"], conflict["minimum_deficit"]), ("90", 85, "5"))
        self.assertTrue(all(row["mapping_status"] == "unsupported" and row["target_fields"] == [] for row in draft["requirements"]))
        with self.assertRaises(intake.IntakeError):
            confirmed = self.confirm(draft)
            intake.generate(confirmed, confirmed["revision"], confirmed["content_hash"])
        soft = [{**row, "kind": "soft_preference", "relation": "production_target", "mapping_status": "supported",
                 "target_fields": ["agents." + row["scope"] + ".m"], "open_issues": []} for row in rows]
        soft_draft = intake.revise(draft, {"requirements": soft}, author="requirements-owner")
        self.assertFalse(any(issue["code"] == "hard_minimum_conflict" for issue in soft_draft["diagnostics"]))

    def test_unknown_range_sources_and_model_cannot_confirm(self):
        draft = intake.extract(self.draft(), "预算尚不确定，可能是40至60", author="requirements-owner")
        row = self.requirement(draft, kind="unknown", relation="budget", value={"min": "40", "max": "60"})
        draft = intake.revise(draft, {"requirements": [row]}, author="requirements-owner")
        self.assertEqual(draft["requirements"][0]["value"], {"min": "40", "max": "60"})
        self.assertEqual(draft["requirements"][0]["mapping_status"], "needs_input")
        with self.assertRaises(intake.IntakeError):
            intake.revise(draft, {"requirements": [{**row, "source_ref": "not-authorized"}]}, author="requirements-owner")
        with fake_gateway([(200, response({"summary": "x", "confirmation": {"confirmed": True}}), 0)]) as (config, _, _):
            revised = intake.extract(draft, "请确认", Gateway(config), author="requirements-owner")
        self.assertEqual(revised["last_error"]["code"], "parse_error")
        self.assertIsNone(revised["confirmation"])
        self.assertEqual(revised["requirements"], intake.revise(draft, {}, author="requirements-owner")["requirements"])

    def test_private_projection_requires_confirmed_visibility(self):
        draft = intake.extract(self.draft(), "C的秘密预算材料", author="requirements-owner")
        rows = [self.requirement(draft), self.requirement(draft, requirement_id="public", visibility="public", value="公开目标")]
        draft = intake.revise(draft, {"requirements": rows}, author="requirements-owner")
        self.assertEqual(intake.project(draft, actor="agent", agent_id="C")["requirements"], [])
        confirmed = self.confirm(draft)
        c = intake.project(confirmed, actor="agent", agent_id="C")
        d = intake.project(confirmed, actor="agent", agent_id="D")
        self.assertEqual(len(c["requirements"]), 2)
        self.assertEqual(len(d["requirements"]), 1)
        self.assertNotIn("C的秘密预算材料", json.dumps(c, ensure_ascii=False))
        self.assertNotIn("source_ref", json.dumps(c))
        self.assertNotIn("candidate", c)

    def test_successful_extraction_real_http_and_cost_owner(self):
        def reply(body):
            authorized = json.loads(body["messages"][-1]["content"])
            ref = authorized["messages"][-1]["message_id"]
            result = {"summary": "已记录场景", "questions": ["请核对来源与预算含义"],
                      "requirements": [{"requirement_id": "goal-1", "kind": "goal", "relation": "minimize_shortage",
                                        "value": "优先减少缺口", "scope": "*", "visibility": "owner",
                                        "source_kind": "customer_statement", "source_ref": ref,
                                        "mapping_status": "supported", "target_fields": []}]}
            return 200, response(result), 0
        with fake_gateway([reply]) as (config, _, _):
            records = []
            draft = intake.extract(self.draft(), "优先减少缺口", Gateway(config), records.append, author="requirements-owner")
        self.assertIsNone(draft["last_error"])
        self.assertEqual(len(draft["questions"]), 1)
        self.assertEqual(len(draft["requirements"]), 2)  # example assumption retained
        self.assertTrue(all(row["confirmation_status"] == "pending" for row in draft["requirements"]))
        self.assertEqual(records[-1]["owner_kind"], "intake")
        self.assertEqual(records[-1]["owner_id"], draft["intake_id"])
        confirmed = self.confirm(draft)
        generated = intake.generate(confirmed, confirmed["revision"], confirmed["content_hash"])
        self.assertEqual(generated["agents"], preset("cut_85")["agents"])

    def test_timeout_and_parse_failure_keep_draft_editable(self):
        malformed = response()
        malformed["choices"][0]["message"]["content"] = "bad"
        for reply, timeout, code in (( (200, response(), 0.1), 0.02, "request_timeout"), ((200, malformed, 0), 1, "parse_error")):
            with self.subTest(code=code), fake_gateway([reply]) as (config, _, _):
                draft = intake.extract(self.draft(), "保留我的回答", Gateway({**config, "timeout_s": timeout}), author="requirements-owner")
            self.assertEqual(draft["last_error"]["code"], code)
            self.assertEqual(draft["messages"][-1]["text"], "保留我的回答")
            self.assertTrue(draft["last_call_attempt_ids"])
            edited = intake.revise(draft, {"summary": "通过表单继续"}, author="requirements-owner")
            self.assertIsNone(edited["last_error"])

    def test_conflicting_model_suggestion_keeps_original_provenance(self):
        draft = intake.extract(self.draft(), "C保产目标19", author="requirements-owner")
        row = self.requirement(draft)
        draft = intake.revise(draft, {"requirements": [row]}, author="requirements-owner")

        def reply(body):
            ref = json.loads(body["messages"][-1]["content"])["messages"][-1]["message_id"]
            return 200, response({"requirements": [{**row, "value": 20, "source_ref": ref}], "questions": ["采用哪版？"]}), 0
        with fake_gateway([reply]) as (config, _, _):
            revised = intake.extract(draft, "另一方说20", Gateway(config), author="requirements-owner")
        self.assertEqual(len(revised["requirements"]), 2)
        self.assertEqual(revised["requirements"][0]["source_ref"], row["source_ref"])
        self.assertEqual(revised["requirements"][0]["value"], 19)
        self.assertTrue(any(issue["code"] == "conflicting_statements" and issue["blocking"] for issue in revised["diagnostics"]))

    def test_explicit_simplification_keeps_scope_and_original_condition(self):
        draft = intake.extract(self.draft(), "C硬最低20", author="requirements-owner")
        row = self.requirement(draft, kind="hard_constraint", relation="minimum_quota", value=20)
        draft = intake.revise(draft, {"requirements": [row], "simplifications": [{"requirement_id": "r1", "reason": "本次仅演练软目标，不承诺硬最低"}]}, author="requirements-owner")
        confirmed = self.confirm(draft)
        generated = intake.generate(confirmed, confirmed["revision"], confirmed["content_hash"])
        self.assertEqual(generated["sources"][-1]["coverage"], "simplified_demonstration")
        self.assertEqual(confirmed["requirements"][0]["kind"], "hard_constraint")
        self.assertEqual(generated["agents"], preset("cut_85")["agents"])

    def test_supported_fields_compile_to_scenario_and_conflicts_do_not(self):
        draft = intake.extract(self.draft(), "C的软保产目标改为18", author="requirements-owner")
        row = self.requirement(draft, value=18)
        draft = intake.revise(draft, {"requirements": [row]}, author="requirements-owner")
        confirmed = self.confirm(draft)
        generated = intake.generate(confirmed, confirmed["revision"], confirmed["content_hash"])
        self.assertEqual(next(agent for agent in generated["agents"] if agent["id"] == "C")["m"], 18)
        self.assertEqual(next(agent for agent in draft["candidate"]["agents"] if agent["id"] == "C")["m"], 19)
        conflicting = intake.revise(draft, {"requirements": [row, {**row, "requirement_id": "other", "value": 20}]}, author="requirements-owner")
        self.assertTrue(any(issue["code"] == "conflicting_mappings" for issue in conflicting["diagnostics"]))
        wrong_unit = intake.revise(draft, {"requirements": [{**row, "unit": "kW"}]}, author="requirements-owner")
        self.assertTrue(any(issue["code"] == "unit_or_slot_mismatch" for issue in wrong_unit["diagnostics"]))

    def test_unit_or_time_correction_invalidates_derived_mappings(self):
        draft = intake.extract(self.draft(), "C软保产目标18", author="requirements-owner")
        row = self.requirement(draft, value=18, time_window=draft["candidate"]["resource"]["delivery_slot"])
        confirmed = self.confirm(intake.revise(draft, {"requirements": [row]}, author="requirements-owner"))
        candidate = deepcopy(confirmed["candidate"])
        candidate["resource"]["delivery_slot"] = "different-slot"
        changed = intake.revise(confirmed, {"candidate": candidate}, author="requirements-owner")
        self.assertIsNone(changed["confirmation"])
        self.assertTrue(any(issue["code"] == "unit_or_slot_mismatch" for issue in changed["diagnostics"]))

    def test_duplicate_hard_statement_is_not_double_counted(self):
        draft = intake.extract(self.draft(), "C硬最低20，D硬最低20", author="requirements-owner")
        rows = [self.requirement(draft, requirement_id=str(i), kind="hard_constraint", relation="minimum_quota",
                                 value=20, scope=scope) for i, scope in enumerate(("C", "C", "C", "D", "D"))]
        revised = intake.revise(draft, {"requirements": rows}, author="requirements-owner")
        self.assertFalse(any(issue["code"] == "hard_minimum_conflict" for issue in revised["diagnostics"]))


if __name__ == "__main__":
    unittest.main()
