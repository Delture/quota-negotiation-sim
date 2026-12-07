"""园区配额谈判的本地网页入口。"""

import argparse
import errno
import json
import re
import socket
import sqlite3
import sys
import threading
import webbrowser
from collections import Counter
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from legacy import db
from legacy import export_replay
from legacy.baselines import RuleAgentPool, compute_period_metrics, get_round_orders, solve_full_info_optimum
from legacy.config import MAX_ROUNDS, SCENARIOS
from legacy.market import MarketEnv
from legacy.pi_agents import (MODELS, MockAgentPool, PiAgentPool, application_root, get_runtime_info,
                       redact_credentials, resource_path, validate_custom_settings)
from legacy.run_experiment import TOKEN_FIELDS, make_plan, period_names


PRESETS = [
    dict(id="custom", label="自定义 OpenAI 兼容", base_url="", model="", api_key="", extra_headers={}),
    dict(id="magpie", label="本地 Magpie (Flash)", base_url="http://127.0.0.1:3425/v1",
         model=MODELS["magpie"], api_key="magpie", extra_headers={"x-openai-actor-authorization": "magpie"}),
    dict(id="deepseek", label="DeepSeek 官方", base_url="https://api.deepseek.com/v1",
         model=MODELS["deepseek"], api_key="", extra_headers={}),
]


def default_db_path():
    root = application_root()
    path = root / "data/negotiation.db"
    previous = root / "output/negotiation.db"
    if not getattr(sys, "frozen", False) and not path.exists() and previous.is_file():
        return previous
    return path


def _boolean(body, name):
    value = body.get(name, False)
    if type(value) is not bool:
        raise ValueError(f"{name} 须为布尔值")
    return value


def _pi_options(body):
    default = "custom" if body.get("base_url") or body.get("model") else "magpie"
    preset_id = body.get("preset", default)
    preset = next((p for p in PRESETS if p["id"] == preset_id), None)
    if preset is None:
        raise ValueError("未知的模型预设")
    options = {k: body.get(k, preset[k]) for k in ("base_url", "model", "api_key", "extra_headers")}
    validate_custom_settings(**options)
    options["base_url"] = options["base_url"].strip()
    options["model"] = options["model"].strip()
    # 保留原生后端；用户编辑了预设的地址、模型或请求头时，交给 custom 配置。
    native = all(options[k] == preset[k] for k in ("base_url", "model", "extra_headers"))
    if preset_id == "magpie":
        native = native and options["api_key"] == preset["api_key"]
    options["backend"] = preset_id if native else "custom"
    return options


def _plan(body, demo):
    if demo:
        plan = make_plan(argparse.Namespace(demo=True, offline=_boolean(body, "offline")))
    else:
        mode, scenario = body.get("mode", "rule"), body.get("scenario", "two_period")
        if mode not in ("pi", "rule", "mock") or scenario not in ("two_period", *SCENARIOS):
            raise ValueError("未知的谈判模式或场景")
        index = body.get("run_index", 0)
        if type(index) is not int or index < 0:
            raise ValueError("run_index 须为非负整数")
        plan = [(scenario, mode, _boolean(body, "hide_reason"), index)]
    options = _pi_options(body) if any(mode == "pi" for _, mode, _, _ in plan) else {}
    return plan, options


def list_runs(db_path):
    # 一条查询同时读到场次、末次快照和成交笔数，轮询时也能看到已提交的成交。
    sql = """
        SELECT r.id, r.created_at, r.metadata,
               (SELECT COUNT(*) FROM period_snapshots WHERE run_id=r.id),
               (SELECT COUNT(*) FROM trades WHERE run_id=r.id),
               (SELECT data FROM period_snapshots WHERE run_id=r.id ORDER BY period_idx DESC LIMIT 1)
        FROM runs r ORDER BY r.id DESC
    """
    runs = []
    with closing(sqlite3.connect(db_path)) as conn:
        for run_id, timestamp, raw_meta, periods, trades, raw_last in conn.execute(sql):
            meta = json.loads(raw_meta)
            last = json.loads(raw_last) if raw_last else {}
            metrics = last.get("metrics", {})
            final = metrics.get("final_welfare", last.get("welfare"))
            delta = metrics.get("delta_welfare")
            if delta is None and final is not None and last.get("initial_welfare") is not None:
                delta = final - last["initial_welfare"]
            method = meta.get("method") or ("llm" if meta.get("mode") == "pi" else meta.get("mode"))
            runs.append(dict(run_id=run_id, created_at=timestamp, method=method, scenario=meta.get("scenario"),
                             model=meta.get("model"), hide_reason=meta.get("hide_reason", False), metadata=meta,
                             summary=dict(periods=periods, final_welfare=final, delta_welfare=delta,
                                          trade_count=trades)))
    return runs


class Job:
    def __init__(self):
        self.id = uuid4().hex
        self.lock = threading.Lock()
        self.data = dict(job_id=self.id, status="running", stage="准备谈判", current_period=0,
                         current_round=0, max_rounds=MAX_ROUNDS, progress_logs=[], live_run_id=None,
                         completed_run_ids=[], error=None)

    def update(self, text=None, completed=None, **changes):
        with self.lock:
            self.data.update(changes)
            if completed is not None:
                self.data["completed_run_ids"].append(completed)
            if text:
                timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
                self.data["progress_logs"].append(dict(ts=timestamp, text=text))

    def snapshot(self):
        with self.lock:
            return deepcopy(self.data)


class NegotiationApp:
    def __init__(self, db_path):
        self.db_path = Path(db_path).resolve()
        self.exports = self.db_path.parent / "exports"
        db.init_db(self.db_path)
        self.optima = {}
        for name in SCENARIOS:
            start = perf_counter()
            self.optima[name] = solve_full_info_optimum(name)
            self.optima[name]["elapsed_sec"] = perf_counter() - start
        self.jobs = {}
        self.threads = set()
        self.pools = set()
        self.lock = threading.Lock()
        self.stopping = threading.Event()

    def _check_running(self):
        if self.stopping.is_set():
            raise RuntimeError("服务正在关闭")

    def start(self, body, demo=False):
        plan, options = _plan(body, demo)
        job = Job()
        worker = threading.Thread(target=self._work, args=(job, plan, options), name=f"run-{job.id}")
        with self.lock:
            self._check_running()
            self.jobs[job.id] = job
            self.threads.add(worker)
            worker.start()
        return dict(job_id=job.id, status="running")

    def _work(self, job, plan, options):
        try:
            for n, (scenario, mode, hidden, index) in enumerate(plan, 1):
                self._check_running()
                label = {"rule": "规则", "pi": "真实 pi", "mock": "离线 mock"}[mode]
                stage = f"第 {n}/{len(plan)} 场 · {label} · {scenario}" + (" · 无理由" if hidden else "")
                job.update(stage, stage=stage, live_run_id=None, current_period=0, current_round=0)
                run_id = self._play(job, scenario, mode, hidden, index, options)
                job.update(f"场次 #{run_id} 已完成", completed=run_id)
            job.update(status="done", stage="已完成")
        except Exception as exc:
            credentials = (options.get("api_key"), *(options.get("extra_headers") or {}).values())
            message = redact_credentials(str(exc), credentials)
            job.update(message, status="error", stage="已停止", error=message)
        finally:
            with self.lock:
                self.threads.discard(threading.current_thread())

    def _play(self, job, scenario, mode, hidden, index, options):
        names = period_names(scenario)
        env = MarketEnv(names[0])
        orders = get_round_orders(index)
        meta = dict(scenario=scenario, mode=mode, method="llm" if mode == "pi" else mode, backend=None,
                    model="mock" if mode == "mock" else None, hide_reason=hidden, run_index=index)
        if mode == "pi":
            # 查询参数也可能含访问令牌，回放只需要接口位置和模型名。
            public_url = urlsplit(options["base_url"])._replace(query="", fragment="").geturl()
            key = (options["api_key"],)
            meta.update(backend=options["backend"], model=redact_credentials(options["model"], key),
                        base_url=redact_credentials(public_url, key))
            pool = PiAgentPool(hide_reason=hidden, **options)
        elif mode == "mock":
            pool = MockAgentPool(hide_reason=hidden)
        else:
            pool = RuleAgentPool()

        with closing(pool):
            with self.lock:
                self._check_running()
                if mode == "pi":
                    self.pools.add(pool)
            try:
                run_id = db.create_run(self.db_path, meta)
                job.update(f"已创建场次 #{run_id}", live_run_id=run_id)
                for period, name in enumerate(names, 1):
                    self._check_running()
                    if period > 1:
                        settings = SCENARIOS[name]
                        env.reset_period(period, settings["total_supply"], settings["initial_quota"])
                        if mode != "rule":
                            pool.reset_period()
                    job.update(f"时段 {period} 开始 · {name}", current_period=period, current_round=0)
                    self._play_period(job, run_id, name, mode, hidden, env, orders, pool)
            finally:
                with self.lock:
                    self.pools.discard(pool)
        return run_id

    def _play_period(self, job, run_id, name, mode, hidden, env, orders, pool):
        start = perf_counter()
        initial = env.snapshot()
        actions, trades, totals = [], [], Counter()
        for order in orders:
            self._check_running()
            views = {i: env.get_agent_view(i, hide_reason=hidden) for i in order}
            decision = pool.decide_round(views)
            errors = {}
            if mode == "rule":
                submitted = decision
            else:
                submitted, stats = decision
                totals.update({k: stats[k] for k in (*TOKEN_FIELDS, "calls", "timeouts", "parse_errors")})
                errors = stats["errors"]
            self._check_running()
            if hidden:
                for action in submitted.values():
                    action.pop("reason", None)
            log = env.step(submitted, order)
            for event in log["actions"]:
                if event["agent_id"] in errors:
                    event["agent_error"] = errors[event["agent_id"]]
            db.save_round(self.db_path, run_id, log)
            actions.extend(log["actions"])
            trades.extend(log["trades"])
            idx = log["round_idx"]
            job.update(f"时段 {env.period_idx} 第 {idx} 轮已保存，成交 {len(log['trades'])} 笔",
                       current_round=idx)
        if mode == "pi" and totals["calls"] == totals["timeouts"] + totals["parse_errors"]:
            detail = next((a["agent_error"] for a in actions if a.get("agent_error")), "无有效动作")
            raise RuntimeError(f"场次 #{run_id} 时段 {env.period_idx} 的模型调用全部失败，{detail}")
        totals["elapsed_sec"] = perf_counter() - start
        final = env.snapshot()
        final["scenario"] = name
        bound = self.optima[name]
        metrics = compute_period_metrics(initial, final, trades, actions, bound["optimal_welfare"], totals)
        metrics.update({k: totals[k] for k in (*TOKEN_FIELDS, "parse_errors")})
        metrics.update(model_calls=totals["calls"] if mode == "pi" else 0, optimal_solve_sec=bound["elapsed_sec"])
        db.save_period_snapshot(self.db_path, run_id, final, metrics)
        job.update(f"时段 {env.period_idx} 已结算，期末福利 {final['welfare']}")

    def close(self):
        with self.lock:
            self.stopping.set()
            for pool in self.pools:
                pool.cancel()
            workers = list(self.threads)
        for worker in workers:
            worker.join()

    def export(self, run_ids):
        if not isinstance(run_ids, list) or not run_ids or any(
                type(i) is not int or not 0 < i < 2**63 for i in run_ids):
            raise ValueError("run_ids 须为非空的正整数列表")
        filename = f"replay-{uuid4().hex}.html"
        path = export_replay.export_replay_html(self.db_path, run_ids, self.exports / filename)
        return dict(path=str(path), filename=filename, download_url=f"/api/download/{filename}")


class RequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        """页面会频繁轮询，进度统一在任务日志中展示。"""

    def _send(self, code, data, content_type, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _json(self, data, code=200):
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(code, encoded, "application/json; charset=utf-8")

    def _get(self, app, path):
        if path == "/":
            self._send(200, resource_path("web/orca_app.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/runtime":
            runtime = get_runtime_info()
            runtime.pop("pi_cmd")
            self._json(dict(**runtime, db_path=str(app.db_path), presets=PRESETS))
        elif path == "/api/optima":
            self._json(app.optima)
        elif path == "/api/runs":
            self._json(dict(runs=list_runs(app.db_path)))
        elif match := re.fullmatch(r"/api/runs/([0-9]+)", path):
            run_id = int(match[1])
            if not 0 < run_id < 2**63:
                raise KeyError
            replay = db.load_run_for_replay(app.db_path, run_id)
            self._json(dict(**replay, optima=app.optima))
        elif match := re.fullmatch(r"/api/jobs/([^/]+)", path):
            with app.lock:
                job = app.jobs[match[1]]
            self._json(job.snapshot())
        elif match := re.fullmatch(r"/api/download/(replay-[0-9a-f]{32}\.html)", path):
            filename = match[1]
            self._send(200, (app.exports / filename).read_bytes(), "text/html; charset=utf-8", filename)
        else:
            self._json(dict(error="找不到该接口"), 404)

    def _post(self, app, path):
        if path not in ("/api/run", "/api/run-demo", "/api/export-html"):
            self._json(dict(error="找不到该接口"), 404)
            return
        if self.headers.get_content_type() != "application/json":
            self._json(dict(error="请使用 application/json 发送请求"), 415)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024 * 1024:
            raise ValueError("JSON 请求体为空或过大")
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except (ValueError, UnicodeError):
            raise ValueError("无法读取 JSON 请求体") from None
        if not isinstance(body, dict):
            raise ValueError("请求体须为 JSON 对象")
        if path == "/api/export-html":
            self._json(app.export(body.get("run_ids")))
        else:
            self._json(app.start(body, demo=path == "/api/run-demo"), 202)

    def _handle(self, route):
        try:
            route(self.server.app, urlsplit(self.path).path)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except (FileNotFoundError, KeyError):
            self._json(dict(error="找不到该记录或文件"), 404)
        except ValueError as exc:
            self._json(dict(error=str(exc)), 400)
        except RuntimeError as exc:
            self._json(dict(error=str(exc)), 503)
        except (OSError, sqlite3.Error):
            self._json(dict(error="无法读取或写入本地数据"), 500)

    def do_GET(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)


class LocalServer(ThreadingHTTPServer):
    app = None
    allow_reuse_address = sys.platform != "win32"
    allow_reuse_port = False

    def __init__(self, address):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, RequestHandler)

    def server_close(self):
        super().server_close()
        if self.app is not None:
            self.app.close()


def create_server(host="127.0.0.1", port=8765, db_path=None, *, exact_port=False):
    """绑定实际端口，可传 0 让操作系统分配；仅在端口占用时尝试下一个。"""
    if not 0 <= port <= 65535:
        raise ValueError("端口须在 0–65535 之间")
    for candidate in range(port, 65536):
        try:
            server = LocalServer((host, candidate))
            break
        except OSError as exc:
            if exact_port or candidate == 65535 or (exc.errno != errno.EADDRINUSE and
                                      getattr(exc, "winerror", None) not in (10013, 10048)):
                raise
    try:
        server.app = NegotiationApp(db_path if db_path is not None else default_db_path())
        export_replay.TEMPLATE = resource_path("web/replay_template.html")
        return server
    except BaseException:
        server.server_close()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port-file", type=Path, help="向桌面壳回报已绑定的端口，删除此文件即关闭服务")
    parser.add_argument("--check-portable", action="store_true", help="输出运行时和资源检查结果后退出")
    args = parser.parse_args(argv)
    if args.check_portable:
        info = get_runtime_info()
        assets = ("web/orca_app.html", "web/replay_template.html", "pi_config/models.json")
        info["missing_files"] = [name for name in assets if not resource_path(name).is_file()]
        info["db_path"] = str((args.db or default_db_path()).resolve())
        info["portable_ready"] = info["pi_ready"] and info["pi_source"] == "bundled" and not info["missing_files"]
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["portable_ready"] else 1

    with create_server(args.host, args.port, args.db, exact_port=args.port_file is not None) as server:
        host, port = server.server_address[:2]
        if args.port_file:
            ready = args.port_file.with_suffix(".tmp")
            ready.write_text(str(port), encoding="ascii")
            ready.replace(args.port_file)
            server.timeout = 0.2
            while args.port_file.exists():
                server.handle_request()
            return 0
        if host in ("0.0.0.0", "::"):
            host = "localhost"
        url = f"http://{'[' + host + ']' if ':' in host else host}:{port}/"
        print(f"园区配额谈判已启动 {url}", flush=True)
        print("关闭此窗口将停止服务，也可以按 Ctrl+C 退出。", flush=True)
        try:
            if not args.no_browser:
                webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            print("正在关闭服务并回收谈判进程", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
