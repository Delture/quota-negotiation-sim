import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from legacy import app
from legacy import db
from legacy import pi_agents
from legacy.baselines import RuleAgentPool, solve_full_info_optimum
from legacy.config import ENTERPRISES, MAX_ROUNDS, SCENARIOS
from legacy.market import MarketEnv
from legacy.pi_agents import PiAgentPool, get_runtime_info, resolve_pi_command


class RuntimeTests(unittest.TestCase):
    def test_external_runtime_and_frozen_resources(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            exe, assets = root / "园区应用.exe", root / "_internal"
            node = root / "runtime/node/node.exe"
            cli = root / "runtime/pi/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
            node.parent.mkdir(parents=True)
            cli.parent.mkdir(parents=True)
            node.touch()
            cli.touch()
            (assets / "pi_config").mkdir(parents=True)
            (assets / "pi_config/models.json").write_text("{}", encoding="utf-8")
            with patch.object(sys, "executable", str(exe)), patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(assets), create=True), \
                    patch("legacy.pi_agents.shutil.which", return_value="system-pi"):
                self.assertEqual(resolve_pi_command(), ([str(node), str(cli)], "bundled"))
                self.assertEqual(pi_agents.resource_path("pi_config/models.json"), assets / "pi_config/models.json")
                probe = StringIO()
                with patch("legacy.pi_agents.subprocess.run") as version, redirect_stdout(probe):
                    version.return_value.stdout = "1.7.0\n"
                    self.assertEqual(app.main(["--check-portable"]), 1)  # 此测试目录只有模型配置。
                    version.assert_called_once()
                    self.assertEqual(version.call_args.args[0], [str(node), str(cli), "--version"])
                result = json.loads(probe.getvalue())
                self.assertTrue(result["pi_ready"])
                self.assertIn("web/orca_app.html", result["missing_files"])
                self.assertFalse(result["portable_ready"])
                cli.unlink()
                self.assertEqual(resolve_pi_command(), (["system-pi"], "system"))
                with patch("legacy.pi_agents.shutil.which", return_value=None):
                    self.assertFalse(get_runtime_info()["pi_ready"])
                    self.assertEqual(resolve_pi_command(), ([], "missing"))

    def test_source_database_fallback_and_frozen_default(self):
        with tempfile.TemporaryDirectory() as folder, patch("legacy.pi_agents.ROOT", Path(folder).resolve()) as root:
            default, legacy = root / "data/negotiation.db", root / "output/negotiation.db"
            self.assertEqual(app.default_db_path(), default)
            db.create_run(legacy, {"method": "rule"})
            self.assertEqual(app.default_db_path(), legacy)
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(root / "run.exe")):
                self.assertEqual(app.default_db_path(), default)
            db.init_db(default)
            self.assertEqual(app.default_db_path(), default)

    def test_cli_opens_bound_url_and_closes_on_keyboard_interrupt(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(StringIO()), \
                patch.object(app.LocalServer, "serve_forever", side_effect=KeyboardInterrupt), \
                patch("legacy.app.webbrowser.open") as browser:
            args = ["--port", "0", "--db", str(Path(folder) / "cli.db")]
            self.assertEqual(app.main(args), 0)
            browser.assert_called_once()
            self.assertRegex(browser.call_args.args[0], r"^http://127\.0\.0\.1:[1-9][0-9]*/$")
            browser.reset_mock()
            self.assertEqual(app.main(args + ["--no-browser"]), 0)
            browser.assert_not_called()


@unittest.skipUnless(os.environ.get('NEGO_ENABLE_LIVE_TESTS') == '1' and
                     os.environ.get('NEGO_LIVE_CALL_BUDGET') and
                     os.environ.get('NEGO_LIVE_CREDENTIALS_CONFIRMED') == '1',
                     '真实模型未启用；需显式开关、调用预算和凭据确认')
class CustomPiIntegrationTests(unittest.TestCase):
    def test_five_real_custom_agents_one_round(self):
        if not resolve_pi_command()[0]:
            self.skipTest("本机没有 pi 运行时")
        try:
            with socket.create_connection(("127.0.0.1", 3425), timeout=2):
                pass
        except OSError:
            self.skipTest("本地 Magpie 网关未运行")
        env = MarketEnv()
        with closing(PiAgentPool(backend="custom", base_url="http://127.0.0.1:3425/v1", api_key="magpie",
                                 model="workbuddy/deepseek-v4.1-flash",
                                 extra_headers={"x-openai-actor-authorization": "magpie"})) as pool:
            profile = Path(pool._profile.name)
            provider = json.loads((profile / "models.json").read_text(encoding="utf-8"))["providers"]["custom"]
            agent = pool._agents["A"]
            self.assertEqual(provider["api"], "openai-completions")
            self.assertEqual(agent.env[provider["apiKey"].removeprefix("$")], "magpie")
            self.assertEqual(agent.env[provider["headers"]["x-openai-actor-authorization"][1:]], "magpie")
            self.assertEqual(agent.cmd[agent.cmd.index("--provider") + 1], "custom")
            actions, stats = pool.decide_round({i: env.get_agent_view(i) for i in ENTERPRISES})
            self.assertEqual(set(actions), set(ENTERPRISES))
            self.assertEqual((stats["calls"], stats["timeouts"]), (5, 0), stats["errors"])
            # 和原 Magpie 测试一样，偶发的动作格式错误可降级，RPC 或鉴权失败必须报错。
            self.assertTrue(all(e == "模型回复中没有符合动作格式的 JSON" for e in stats["errors"].values()),
                            stats["errors"])
            self.assertLess(stats["parse_errors"], 5)
            self.assertGreater(stats["input_tokens"], 0)
            self.assertGreater(stats["output_tokens"], 0)
            processes = [a.process for a in pool._agents.values()]
            self.assertTrue(all(p is not None and p.poll() is None for p in processes))
            self.assertEqual(len({p.pid for p in processes}), 5)
            self.assertEqual(len(env.step(actions, ENTERPRISES)["actions"]), 5)
            print(f"custom RPC | 5 个 pi 进程 | {5 - stats['parse_errors']} 个有效回复 | "
                  f"{stats['total_tokens']} tokens", flush=True)
        self.assertTrue(all(p.returncode == 0 for p in processes))
        self.assertFalse(profile.exists())


class HttpAppTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "data.db"
        self.server = app.create_server(port=0, db_path=self.db_path)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = build_opener(ProxyHandler({}))

    def stop_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            reply = self.client.open(request, timeout=10)
        except HTTPError as exc:
            reply = exc
        with reply:
            content = reply.read()
            if reply.headers.get_content_type() == "application/json":
                content = json.loads(content)
            return reply.status, content, reply.headers

    def start(self, body, path="/api/run"):
        status, result, _ = self.request(path, body)
        self.assertEqual((status, result.get("status")), (202, "running"), result)
        return result["job_id"]

    def wait_for_job(self, job_id, expected="done"):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status, job, _ = self.request("/api/jobs/" + job_id)
            self.assertEqual(status, 200)
            if job["status"] != "running":
                self.assertEqual(job["status"], expected, job)
                return job
            time.sleep(0.02)
        self.fail(f"任务 {job_id} 未完成")

    def test_runtime_optima_and_home(self):
        status, runtime, _ = self.request("/api/runtime")
        self.assertEqual(status, 200)
        self.assertEqual(set(runtime), {"pi_ready", "pi_source", "pi_version", "node_path", "db_path", "presets"})
        self.assertIs(type(runtime["pi_ready"]), bool)
        self.assertTrue(Path(runtime["db_path"]).samefile(self.db_path))
        self.assertEqual([p["id"] for p in runtime["presets"]], ["custom", "magpie", "deepseek"])
        self.assertEqual([p["api_key"] for p in runtime["presets"]], ["", "magpie", ""])
        self.assertEqual(runtime["presets"][1]["extra_headers"], {"x-openai-actor-authorization": "magpie"})
        status, bounds, _ = self.request("/api/optima")
        self.assertEqual(status, 200)
        self.assertEqual(set(bounds), set(SCENARIOS))
        for name in SCENARIOS:
            self.assertEqual(bounds[name]["optimal_welfare"], solve_full_info_optimum(name)["optimal_welfare"])

        # 独立验证路由查找的资源名称。前端并行开发期间也可使用仓库已有的 HTML 样本。
        page = pi_agents.resource_path("web/orca_app.html")
        if not page.is_file():
            page = pi_agents.resource_path("web/replay_template.html")
        with patch("legacy.app.resource_path", return_value=page) as locate:
            status, html, headers = self.request("/")
        locate.assert_called_once_with("web/orca_app.html")
        self.assertEqual((status, headers.get_content_type(), html), (200, "text/html", page.read_bytes()))

    def test_rule_mock_history_replay_and_download(self):
        rule = self.wait_for_job(self.start({"mode": "rule", "scenario": "two_period"}))
        secret = "sample-private-input-for-offline-job"
        mock = self.wait_for_job(self.start({"mode": "mock", "scenario": "tight_budget_100", "hide_reason": True,
                                            "run_index": 4, "api_key": secret}))
        self.assertEqual(rule["current_period"], 2)
        self.assertEqual(mock["current_round"], MAX_ROUNDS)
        ids = [mock["live_run_id"], rule["live_run_id"]]
        status, page, _ = self.request("/api/runs")
        self.assertEqual(status, 200)
        self.assertEqual([row["run_id"] for row in page["runs"]], ids)
        for row, job, periods in zip(page["runs"], (mock, rule), (1, 2)):
            rid = row["run_id"]
            self.assertEqual(job["completed_run_ids"], [rid])
            self.assertEqual(set(job), {"job_id", "status", "stage", "current_period", "current_round",
                                        "max_rounds", "progress_logs", "live_run_id", "completed_run_ids", "error"})
            self.assertTrue(all(set(line) == {"ts", "text"} for line in job["progress_logs"]))
            status, detail, _ = self.request(f"/api/runs/{rid}")
            self.assertEqual(status, 200)
            self.assertEqual(set(detail.pop("optima")), set(SCENARIOS))
            self.assertEqual(detail, db.load_run_for_replay(self.db_path, rid))
            self.assertEqual(row["metadata"], detail["run"]["metadata"])
            self.assertEqual(len(detail["actions"]), periods * MAX_ROUNDS * len(ENTERPRISES))
            last = detail["period_snapshots"][-1]["metrics"]
            self.assertEqual(row["summary"], dict(periods=periods, trade_count=len(detail["trades"]),
                                                  final_welfare=last["final_welfare"], delta_welfare=last["delta_welfare"]))
            if job is mock:
                self.assertTrue(all("reason" not in a["submitted"] for a in detail["actions"]))
        status, export, _ = self.request("/api/export-html", {"run_ids": ids})
        self.assertEqual(status, 200)
        self.assertEqual(export["download_url"], "/api/download/" + export["filename"])
        status, html, headers = self.request(export["download_url"])
        self.assertEqual((status, headers.get_content_type()), (200, "text/html"))
        self.assertIn(export["filename"], headers["Content-Disposition"])
        self.assertEqual(html, Path(export["path"]).read_bytes())
        self.assertIn(b"window.__REPLAY_DATA__", html)
        self.assertNotIn(b"__REPLAY_DATA_JSON__", html)
        self.assertNotIn(secret.encode(), html + self.db_path.read_bytes())

    def test_committed_round_is_visible_during_a_job(self):
        entered, resume = threading.Event(), threading.Event()
        decide = RuleAgentPool.decide_round

        def wait_on_round_two(pool, views):
            if views["A"]["public"]["round_idx"] == 2:
                entered.set()
                if not resume.wait(8):
                    raise RuntimeError("测试等待超时")
            return decide(pool, views)

        with patch.object(RuleAgentPool, "decide_round", wait_on_round_two):
            job_id = self.start({"mode": "rule", "scenario": "normal_100"})
            try:
                self.assertTrue(entered.wait(5))
                _, job, _ = self.request("/api/jobs/" + job_id)
                self.assertEqual((job["status"], job["current_period"], job["current_round"]), ("running", 1, 1))
                _, replay, _ = self.request(f"/api/runs/{job['live_run_id']}")
                self.assertEqual(len(replay["actions"]), len(ENTERPRISES))
                self.assertFalse(replay["period_snapshots"])
                other = self.wait_for_job(self.start({"mode": "mock", "scenario": "cut_85"}))
                self.assertNotEqual(job["live_run_id"], other["live_run_id"])
            finally:
                resume.set()
            self.wait_for_job(job_id)

    def test_offline_demo_uses_the_five_course_runs(self):
        job = self.wait_for_job(self.start({"offline": True, "preset": "custom"}, "/api/run-demo"))
        replays = [self.request(f"/api/runs/{rid}")[1] for rid in job["completed_run_ids"]]
        meta = [r["run"]["metadata"] for r in replays]
        self.assertEqual([(m["scenario"], m["mode"], m["hide_reason"]) for m in meta],
                         [("two_period", "rule", False), ("two_period", "mock", False),
                          ("normal_100", "mock", True), ("tight_budget_100", "rule", False),
                          ("tight_budget_100", "mock", False)])
        self.assertEqual([len(r["period_snapshots"]) for r in replays], [2, 2, 1, 1, 1])

    def test_custom_credentials_do_not_reach_database_or_job_on_failure(self):
        key, header = "sample-private-api-key", "sample-private-header"
        body = dict(mode="pi", scenario="normal_100", preset="magpie", base_url="https://example.invalid/v1",
                    model="course-model", api_key=key, extra_headers={"X-Test": header})
        with patch("legacy.pi_agents.resolve_pi_command", return_value=(["test-pi"], "system")), \
                patch("legacy.pi_agents._PiProcess.prompt", side_effect=RuntimeError(f"测试网关错误 {key} {header}")):
            job = self.wait_for_job(self.start(body), "error")
        self.assertFalse(job["completed_run_ids"])
        _, replay, _ = self.request(f"/api/runs/{job['live_run_id']}")
        meta = replay["run"]["metadata"]
        self.assertEqual((meta["backend"], meta["base_url"], meta["model"]),
                         ("custom", body["base_url"], body["model"]))
        self.assertNotIn("api_key", meta)
        self.assertNotIn("extra_headers", meta)
        for value in (key, header):
            self.assertNotIn(value.encode(), self.db_path.read_bytes())
            self.assertNotIn(value, json.dumps([job, replay, self.request("/api/runtime")[1]]))
        self.assertIn("全部失败", job["error"])

    def test_shutdown_reaps_five_pending_rpc_processes(self):
        if not resolve_pi_command()[0]:
            self.skipTest("本机没有 pi 运行时")
        arrivals, release = queue.Queue(), threading.Event()

        class WaitingGateway(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                arrivals.put((self.path, payload["model"], self.headers["Authorization"], self.headers["X-Test"]))
                release.wait(20)
                self.close_connection = True

        with ThreadingHTTPServer(("127.0.0.1", 0), WaitingGateway) as gateway:
            listener = threading.Thread(target=gateway.serve_forever, kwargs={"poll_interval": 0.02})
            listener.start()
            try:
                key, header = "shutdown-test-key", "literal-$COURSE"
                body = dict(mode="pi", scenario="normal_100", preset="custom", model="course-local",
                            base_url=f"http://127.0.0.1:{gateway.server_port}/v1", api_key=key,
                            extra_headers={"X-Test": header})
                job_id = self.start(body)
                for _ in ENTERPRISES:
                    self.assertEqual(arrivals.get(timeout=10),
                                     ("/v1/chat/completions", "course-local", "Bearer " + key, header))
                with self.server.app.lock:
                    pool, = self.server.app.pools
                processes = [agent.process for agent in pool._agents.values()]
                self.assertEqual(len({p.pid for p in processes}), 5)
                self.stop_server()
                self.assertTrue(all(p.poll() is not None for p in processes))
                self.assertFalse(Path(pool._profile.name).exists())
                job = self.server.app.jobs[job_id].snapshot()
                self.assertEqual(job["status"], "error")
                self.assertFalse(job["completed_run_ids"])
                self.assertFalse(db.load_run_for_replay(self.db_path, job["live_run_id"])["actions"])
            finally:
                release.set()
                gateway.shutdown()
                listener.join()

    def test_invalid_requests_and_busy_port(self):
        for path, body, expected in (
                ("/api/run", {"mode": "pi", "preset": "custom"}, 400), ("/api/run", {"hide_reason": 1}, 400),
                ("/api/jobs/missing", None, 404), ("/api/runs/999", None, 404),
                ("/api/export-html", {"run_ids": []}, 400), ("/api/export-html", {"run_ids": [999]}, 404),
                ("/api/download/data.db", None, 404)):
            with self.subTest(path=path, body=body):
                status, error, _ = self.request(path, body)
                self.assertEqual(status, expected)
                self.assertIn("error", error)
        with app.create_server(port=self.server.server_port, db_path=self.db_path) as second:
            self.assertGreater(second.server_port, self.server.server_port)


if __name__ == "__main__":
    unittest.main()
