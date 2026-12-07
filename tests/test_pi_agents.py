import json
import os
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from legacy.config import ENTERPRISES, MAX_ROUNDS
from legacy.market import MarketEnv
from legacy.pi_agents import MockAgentPool, PiAgentPool, _parse_action, _round_prompt


def views(env, hide_reason=False):
    return {i: env.get_agent_view(i, hide_reason=hide_reason) for i in ENTERPRISES}


class OfflineAgentTests(unittest.TestCase):
    def test_two_periods_and_reason_ablation(self):
        histories = []
        for hidden in (False, True):
            env = MarketEnv()
            pool = MockAgentPool(hide_reason=hidden)
            history = []
            for period in (1, 2):
                if period == 2:
                    public_history = list(env.public_trades)
                    pool.reset_period()
                    env.reset_period(2, 85, 17)
                    view = env.get_agent_view("A", hide_reason=hidden)
                    self.assertEqual(view["public"]["trades"], public_history)
                    self.assertEqual((view["private"]["quota"], view["inbox"], view["outbox"]), (17, [], []))
                for _ in range(MAX_ROUNDS):
                    actions, stats = pool.decide_round(views(env, hidden))
                    self.assertEqual(set(actions), set(ENTERPRISES))
                    self.assertTrue(all(("reason" in a) != hidden for a in actions.values()))
                    self.assertEqual((stats["calls"], stats["total_tokens"], stats["errors"]), (5, 0, {}))
                    log = env.step(actions, ENTERPRISES)
                    history.append(({i: {k: v for k, v in a.items() if k != "reason"}
                                     for i, a in actions.items()}, log["trades"]))
                self.assertGreater(env.welfare, env.initial_welfare)
                self.assertTrue(any(t["period_idx"] == period for t in env.public_trades))
            pool.close()
            histories.append(history)
        self.assertEqual(histories[0], histories[1])

    def test_private_quote_counter_and_budget(self):
        env = MarketEnv("tight_budget_100")
        env.step({"D": dict(action="offer", to_id="B", direction="sell", qty=1, comp=12,
                            reason="仅收发双方可见的说明")}, ENTERPRISES)
        view = env.get_agent_view("B")
        offer = view["inbox"][0]
        prompt = _round_prompt(view, hide_reason=True)
        self.assertNotIn(offer["reason"], prompt)
        self.assertIn(offer["reason"], _round_prompt(view, hide_reason=False))
        data = json.loads(prompt.split("\n", 1)[1])
        self.assertEqual((data["当前账单"], data["剩余预算"], data["买入1单位未付补偿时的净增益"]), (40, 8, 14))
        self.assertEqual(data["我收到的报价"][0]["若接受我的账单"], 54)
        self.assertEqual(env.get_agent_view("C")["inbox"], [])
        pool = MockAgentPool(hide_reason=True)
        actions, _ = pool.decide_round(views(env, hide_reason=True))
        counter = actions["B"]
        self.assertEqual((counter["action"], counter["offer_id"], counter["direction"]),
                         ("counter", offer["offer_id"], "buy"))
        self.assertLessEqual(42 + counter["comp"], 48)
        env.step({"B": counter}, ENTERPRISES)
        actions, _ = pool.decide_round(views(env, hide_reason=True))
        self.assertEqual(actions["D"]["action"], "accept")
        self.assertEqual(len(env.step({"D": actions["D"]}, ENTERPRISES)["trades"]), 1)
        pool.close()

    def test_extracts_and_checks_action_json(self):
        action = dict(action="offer", to_id="E", direction="buy", qty=2, comp=5, reason="含有花括号 } 的理由")
        fenced = "说明 {非JSON}\n```json\n" + json.dumps(action, ensure_ascii=False) + "\n```"
        self.assertEqual(_parse_action(fenced, False), action)
        self.assertNotIn("reason", _parse_action(fenced, True))
        for invalid in ({"action": "accept"}, {**action, "qty": True}, {**action, "comp": "5"},
                        {"action": "invent"}, {"action": "pass", "extra": True}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _parse_action(json.dumps(invalid), False)

    def test_bad_reply_and_timeout_are_separate(self):
        with patch("legacy.pi_agents.shutil.which", return_value="test-pi"):
            pool = PiAgentPool(hide_reason=True)
        self.addCleanup(pool.close)
        with patch.object(pool._agents["A"], "prompt", return_value="格式错误"), \
             patch.object(pool._agents["B"], "prompt", side_effect=TimeoutError("等待超时")):
            subset = {i: view for i, view in views(MarketEnv()).items() if i in ("A", "B")}
            actions, stats = pool.decide_round(subset)
        self.assertEqual(actions, {"A": {"action": "pass", "reason": "parse_error"},
                                   "B": {"action": "pass", "reason": "timeout"}})
        self.assertEqual((stats["parse_errors"], stats["timeouts"], set(stats["errors"])), (1, 1, {"A", "B"}))

    def test_waits_for_settled_after_retry(self):
        with patch("legacy.pi_agents.shutil.which", return_value="test-pi"):
            pool = PiAgentPool()
        self.addCleanup(pool.close)
        agent = pool._agents["A"]
        first = {"role": "assistant", "stopReason": "error", "content": [],
                 "errorMessage": "稍后再试", "usage": {"input": 4, "totalTokens": 4}}
        second = {"role": "assistant", "stopReason": "stop", "usage": {"output": 5, "totalTokens": 5},
                  "content": [{"type": "thinking", "thinking": "内部推理"},
                              {"type": "text", "text": '{"action":"pass","reason":"等待报价"}'}]}
        events = [
            {"type": "response", "id": "round", "success": True, "data": {"disposition": "started"}},
            {"type": "message_end", "message": first}, {"type": "agent_end", "willRetry": True},
            {"type": "message_end", "message": second}, {"type": "turn_end", "message": second},
            {"type": "agent_end", "willRetry": False}, {"type": "agent_settled", "aborted": False},
        ]
        with patch.object(agent, "_start"), patch.object(agent, "_send"), \
             patch.object(agent, "_event", side_effect=events) as receive:
            actions, stats = pool.decide_round({"A": MarketEnv().get_agent_view("A")})
        self.assertEqual(actions["A"], {"action": "pass", "reason": "等待报价"})
        self.assertEqual(receive.call_count, len(events))
        self.assertEqual((stats["total_tokens"], stats["errors"]), (9, {}))

    def test_deepseek_key_sources(self):
        with tempfile.TemporaryDirectory() as folder, patch("legacy.pi_agents.ROOT", Path(folder)), \
             patch("legacy.pi_agents.shutil.which", return_value="test-pi"):
            (Path(folder) / ".env").write_text("DEEPSEEK_API_KEY='local-test-key'\n", encoding="utf-8")
            for env_key, expected in (("", "local-test-key"), ("override-key", "override-key")):
                with patch.dict(os.environ, DEEPSEEK_API_KEY=env_key):
                    pool = PiAgentPool(backend="deepseek")
                try:
                    agent = pool._agents["A"]
                    self.assertEqual(agent.env["DEEPSEEK_API_KEY"], expected)
                    self.assertEqual(agent.cmd[agent.cmd.index("--provider") + 1], "deepseek")
                    self.assertEqual(agent.cmd[agent.cmd.index("--model") + 1], "deepseek-flash")
                finally:
                    pool.close()


@unittest.skipUnless(os.environ.get('NEGO_ENABLE_LIVE_TESTS') == '1' and
                     os.environ.get('NEGO_LIVE_CALL_BUDGET') and
                     os.environ.get('NEGO_LIVE_CREDENTIALS_CONFIRMED') == '1',
                     '真实模型未启用；需显式开关、调用预算和凭据确认')
class MagpieIntegrationTests(unittest.TestCase):
    def test_five_live_agents_two_rounds(self):
        if not (shutil.which("pi.cmd") or shutil.which("pi")):
            self.skipTest("未安装 pi CLI")
        try:
            with socket.create_connection(("127.0.0.1", 3425), timeout=2):
                pass
        except OSError as exc:
            self.skipTest(f"本地 Magpie 网关不可达（{exc}）")
        env, pool = MarketEnv(), PiAgentPool()
        processes, readers = [], []
        parsed_firms = set()
        try:
            for round_idx in (1, 2):
                actions, stats = pool.decide_round(views(env))
                self.assertEqual(set(actions), set(ENTERPRISES))
                self.assertEqual((stats["calls"], stats["timeouts"]), (5, 0))
                # 真实模型偶尔返回非法字段。逐条检查降级，网关或 RPC 错误仍使测试失败。
                self.assertEqual(stats["parse_errors"], len(stats["errors"]))
                for i, detail in stats["errors"].items():
                    self.assertEqual(detail, "模型回复中没有符合动作格式的 JSON")
                    self.assertEqual(actions[i], {"action": "pass", "reason": "parse_error"})
                parsed = set(actions) - set(stats["errors"])
                self.assertTrue(parsed)
                parsed_firms.update(parsed)
                self.assertGreater(stats["elapsed_seconds"], 0)
                self.assertGreater(stats["input_tokens"], 0)
                self.assertGreater(stats["output_tokens"], 0)
                self.assertEqual(stats["total_tokens"], sum(stats[k] for k in
                                 ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")))
                current = [agent.process for agent in pool._agents.values()]
                if round_idx == 1:
                    processes = current
                    readers = [agent.reader for agent in pool._agents.values()]
                    self.assertEqual(len({p.pid for p in processes}), 5)
                self.assertEqual(current, processes)
                self.assertTrue(all(p.poll() is None for p in processes))
                log = env.step(actions, ENTERPRISES)
                kinds = " ".join(f"{i}={a['action']}" for i, a in actions.items())
                print(f"Magpie round {round_idx} | {kinds} | trades={len(log['trades'])} | {stats}", flush=True)
            self.assertEqual(parsed_firms, set(ENTERPRISES))
            pool.reset_period()
            self.assertTrue(all(p.returncode == 0 for p in processes))
            # 新会话握手就能读到消息数，不消耗模型 token。
            for agent in pool._agents.values():
                state = agent._start(monotonic() + 10, pool.backend)
                processes.append(agent.process)
                readers.append(agent.reader)
                self.assertEqual(state["messageCount"], 0)
        finally:
            pool.close()
        self.assertTrue(all(p.returncode == 0 and p.stdout.closed and p.stdin.closed for p in processes))
        self.assertTrue(all(not reader.is_alive() for reader in readers))
        self.assertFalse(Path(pool._profile.name).exists())


if __name__ == "__main__":
    unittest.main()
