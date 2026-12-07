"""园区企业的 pi RPC 决策池和离线决策池。两个池都返回动作字典和本轮统计。"""

import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from legacy.config import ENTERPRISES, calc_bill, calc_utility


ROOT = Path(__file__).resolve().parent.parent
PI_PACKAGE = Path("node_modules/@earendil-works/pi-coding-agent")
PI_ENTRIES = ("dist/bundle/cli.js", "dist/cli.js")
MODELS = {"magpie": "workbuddy/deepseek-v4.1-flash", "deepseek": "deepseek-flash"}
TOKEN_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")


def application_root() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT


def resource_path(relative: str) -> Path:
    """绿色目录允许资源放在 exe 旁，也兼容 PyInstaller 自带的数据目录。"""
    path = application_root() / relative
    if path.is_file():
        return path
    return Path(getattr(sys, "_MEIPASS", ROOT)) / relative


def _cli_in(folder):
    return next((folder / PI_PACKAGE / name for name in PI_ENTRIES
                 if (folder / PI_PACKAGE / name).is_file()), None)


def resolve_pi_command() -> tuple[list[str], str]:
    runtime = application_root() / "runtime"
    node = runtime / "node/node.exe"
    cli = _cli_in(runtime / "pi")
    if node.is_file() and cli:
        return [str(node), str(cli)], "bundled"
    pi = shutil.which("pi.cmd") or shutil.which("pi")
    return ([pi], "system") if pi else ([], "missing")


def _node_path(cmd):
    if len(cmd) == 2:
        return cmd[0]
    if cmd:
        sibling = Path(cmd[0]).with_name("node.exe")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("node.exe") or shutil.which("node") or ""


def get_runtime_info() -> dict:
    cmd, source = resolve_pi_command()
    version = ""
    if cmd:
        try:
            probe = subprocess.run([*cmd, "--version"], capture_output=True, check=True,
                                   encoding="utf-8", errors="replace", timeout=15,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            version = probe.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return dict(pi_ready=bool(version), pi_source=source, pi_version=version,
                node_path=_node_path(cmd), pi_cmd=cmd)


def _deepseek_key():
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    path = application_root() / ".env"
    if not key and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.strip().removeprefix("export ").partition("=")
            if name.strip() == "DEEPSEEK_API_KEY":
                key = value.split(" #", 1)[0].strip().strip("\"'")
                break
    if not key:
        raise ValueError("请在环境变量或项目 .env 中填写 DEEPSEEK_API_KEY")
    return key


def validate_custom_settings(base_url, api_key, model, extra_headers):
    if not isinstance(base_url, str) or not base_url.strip() or not base_url.strip().isprintable():
        raise ValueError("请填写 Base URL")
    try:
        url = urlsplit(base_url.strip())
        valid = url.scheme in ("http", "https") and url.hostname and url.username is None
        if url.port == 0:
            valid = False
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Base URL 需要填写 HTTP 或 HTTPS 接口地址，凭据请填入 API Key")
    if not isinstance(model, str) or not model.strip() or not model.isprintable():
        raise ValueError("请填写模型 ID")
    if api_key is not None and (not isinstance(api_key, str) or any(c in api_key for c in "\0\r\n")):
        raise ValueError("API Key 必须是单行文本")
    if extra_headers is not None and (not isinstance(extra_headers, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", k)
            or not isinstance(v, str) or any(c in v for c in "\0\r\n")
            for k, v in extra_headers.items())):
        raise ValueError("额外请求头须为合法的请求头名称和单行文本值")


def _custom_config(env, base_url, api_key, model, extra_headers):
    # pi 支持 $变量 和 !命令。用变量传递不透明的凭据，用户输入只作为字面值使用。
    env["MARKET_PI_API_KEY"] = api_key or "no-key"
    headers = {}
    for n, (name, value) in enumerate((extra_headers or {}).items()):
        variable = f"MARKET_PI_HEADER_{n}"
        env[variable] = value
        headers[name] = "$" + variable
    compat = dict(supportsStore=False, supportsDeveloperRole=False, supportsReasoningEffort=False)
    if urlsplit(base_url).hostname != "api.openai.com":
        compat["maxTokensField"] = "max_tokens"
    settings = dict(id=model, maxTokens=2048, compat=compat)
    if model == MODELS["magpie"]:
        # 该 Flash 模型需要显式关闭思考，才能在输出限额内给出 JSON 动作。
        settings.update(reasoning=True, thinkingLevelMap={"off": "none"}, contextWindow=1000000)
        compat["supportsReasoningEffort"] = True
    provider = dict(baseUrl=base_url, api="openai-completions", apiKey="$MARKET_PI_API_KEY",
                    authHeader=bool(api_key), models=[settings])
    if headers:
        provider["headers"] = headers
    return {"providers": {"custom": provider}}


def redact_credentials(text, values):
    for secret in sorted({v for v in values if v}, key=len, reverse=True):
        text = text.replace(secret, "[已隐藏]")
    return text


def _system_prompt(agent_id, hide_reason):
    ent = ENTERPRISES[agent_id]
    reason_rule = ("禁止输出自然语言理由，必须省略 reason 字段。" if hide_reason else
                   "另填 reason 字段，用一句可以告诉对方的中文议价理由，保护自己的底价。")
    return (
        f"你是园区企业 {agent_id}（{ent['name']}）。你的谈判风格是{ent['style']}。"
        "在需求和预算约束内提高本企业收益。d 是需求上限，m 是保产配额，"
        "m 以内单位产值为 a，超过 m 为 b，低于 m 的缺口每单位另损失 h。B 是预算。"
        "只输出一个严格的 JSON 动作对象，仅含所选动作需要的字段。对手用公开 quotas 里的企业编号。"
        "action 为 offer 时填 to_id、direction、qty、comp。"
        "direction 从你自己的角度填 buy 或 sell。qty 是正整数，comp 是买方付卖方的总补偿。"
        "counter 引用收到的 offer_id，重新填自己的 direction、qty、comp。"
        "accept 或 reject 只需引用收到的 offer_id。pass 表示跳过。新报价默认到下一轮有效。"
        "首轮若有缺口或可调配余量，选一家同行主动询价。之后优先考虑可行来价。"
        "末轮只能接受、拒绝或跳过。" + reason_rule
    )


def _effect(private, direction, qty, comp):
    """从本企业角度计算一笔交易后的配额、账单和收益变化。"""
    sign = 1 if direction == "buy" else -1
    quota = private["quota"] + sign * qty
    transfer = private["net_transfer"] + sign * comp
    return quota, calc_bill(quota, transfer), calc_utility(private, quota, transfer) - private["utility"]


def _round_prompt(view, hide_reason):
    private = view["private"]
    quota = private["quota"]

    def visible(offer):
        return {k: v for k, v in offer.items() if k != "reason" or not hide_reason}

    inbox = []
    for offer in view["inbox"]:
        direction = "sell" if offer["direction"] == "buy" else "buy"
        new_quota, bill, gain = _effect(private, direction, offer["qty"], offer["comp"])
        inbox.append({**visible(offer), "若接受我的配额": new_quota,
                      "若接受我的账单": bill, "若接受我的收益变化": gain})
    data = {
        "公开市场": view["public"], "我的私有账本": private,
        "当前账单": private["bill"], "剩余预算": private["B"] - private["bill"],
        "买入1单位未付补偿时的净增益": _effect(private, "buy", 1, 0)[2] if quota < private["d"] else None,
        "卖出1单位未收补偿时的净损失": -_effect(private, "sell", 1, 0)[2] if quota > 0 else None,
        "我收到的报价": inbox, "我发出的报价": [visible(o) for o in view["outbox"]],
    }
    if inbox:
        example = {"action": "accept", "offer_id": "收到的报价编号"}
    elif view["public"]["round_idx"] == view["public"]["rules"]["max_rounds"]:
        example = {"action": "pass"}
    else:
        example = {"action": "offer", "to_id": "对手编号", "direction": "sell", "qty": 1, "comp": 3}
    if not hide_reason:
        example["reason"] = "一句议价理由"
    form = json.dumps(example, ensure_ascii=False, separators=(",", ":"))
    return f"格式示例 {form}。请依据本轮账本自定动作和条款。\n" + json.dumps(
        data, ensure_ascii=False, separators=(",", ":"))


def _parse_action(text, hide_reason):
    """允许 JSON 外有代码围栏或说明文字，字段类型和所需条款仍须正确。"""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            action, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        kind = action.get("action")
        if kind not in ("offer", "counter", "accept", "reject", "pass"):
            continue
        allowed = {"action", "from_id", "reason"}
        if hide_reason:
            action.pop("reason", None)
        if not all(isinstance(action[k], str) for k in ("reason", "from_id", "to_id") if k in action):
            continue
        if kind in ("counter", "accept", "reject"):
            allowed.update(("to_id", "offer_id"))
            if not isinstance(action.get("offer_id"), str) or not action["offer_id"]:
                continue
        if kind in ("offer", "counter"):
            allowed.update(("to_id", "direction", "qty", "comp", "valid_until_round"))
            if kind == "offer" and not action.get("to_id"):
                continue
            if action.get("direction") not in ("buy", "sell"):
                continue
            if type(action.get("qty")) is not int or action["qty"] <= 0:
                continue
            comp = action.get("comp")
            if type(comp) not in (int, float) or not 0 <= comp < math.inf:
                continue
            if "valid_until_round" in action and type(action["valid_until_round"]) is not int:
                continue
        if action.keys() <= allowed:
            return action
    raise ValueError("模型回复中没有符合动作格式的 JSON")


class _PiProcess:
    """一家企业独用一个子进程。后台读管道，使 Windows 上的等待也能超时。"""

    def __init__(self, cmd, env, model, cancelled):
        self.cmd = cmd
        self.env = env
        self.model = model
        self.cancelled = cancelled
        self.process = None

    def _send(self, **command):
        self.process.stdin.write(json.dumps(command, ensure_ascii=False).encode("utf-8") + b"\n")
        self.process.stdin.flush()

    def _event(self, deadline):
        while not self.cancelled.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 pi RPC 超时")
            try:
                line = self.lines.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if not line:
                raise BrokenPipeError("pi 已关闭 RPC 输出")
            return json.loads(line)
        raise RuntimeError("谈判已停止")

    def _start(self, deadline, backend):
        self.process = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env,
            cwd=self.env["PI_CODING_AGENT_DIR"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.lines = queue.Queue()

        def read_lines():
            for line in self.process.stdout:
                self.lines.put(line)
            self.lines.put(b"")  # EOF 也唤醒正在等待的线程。

        self.reader = threading.Thread(target=read_lines, daemon=True)
        self.reader.start()
        self._send(type="get_state", id="state")
        while True:
            event = self._event(deadline)
            if event.get("id") == "state" and event["type"] == "response":
                state = event.get("data", {})
                model = state.get("model") or {}
                if not event["success"] or (model.get("provider"), model.get("id")) != (backend, self.model):
                    raise RuntimeError("pi 握手未选中指定模型")
                return state

    def prompt(self, text, timeout, backend, usage):
        deadline = monotonic() + timeout
        if self.cancelled.is_set():
            raise RuntimeError("谈判已停止")
        if self.process is None:
            self._start(deadline, backend)
        self._send(type="prompt", id="round", message=text)
        accepted = settled = False
        answer = error = ""
        while not (accepted and settled):
            event = self._event(deadline)
            kind = event["type"]
            if kind == "response" and event.get("id") == "round":
                if not event["success"] or event.get("data", {}).get("disposition") == "handled":
                    raise RuntimeError("pi 未启动模型推理")
                accepted = True
            elif kind == "message_end" and event["message"]["role"] == "assistant":
                msg = event["message"]
                counts = msg.get("usage", {})
                usage.update({key: counts.get(key, 0) for key in TOKEN_FIELDS})
                answer = "".join(part["text"] for part in msg["content"] if part["type"] == "text")
                error = ""
                if msg.get("stopReason") in ("error", "aborted"):
                    # 网关的错误正文可能回显 Authorization，只保留有助排错的 HTTP 状态码。
                    code = re.search(r"\b[45]\d\d\b", msg.get("errorMessage") or "")
                    error = "模型请求失败" + (f"（HTTP {code[0]}）" if code else "，请检查接口、模型和凭据")
                elif not answer and msg.get("stopReason") == "length":
                    error = "模型达到输出上限，未返回动作正文"
            elif kind == "agent_settled":
                settled = True
                if event.get("aborted"):
                    raise RuntimeError("pi 已中止本次推理")
        if error:  # 自动重试成功时，只取最后一条 assistant 正文。
            raise RuntimeError(error)
        return answer

    def close(self):
        proc = self.process
        if proc is None:
            return
        try:
            proc.stdin.close()  # pi 的正常退出协议是 stdin EOF。
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            if os.name == "nt":  # pi.cmd 启动的 node 也须一并回收。
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                proc.kill()
            proc.wait(timeout=5)
        self.reader.join()
        proc.stdout.close()
        self.process = None


def _round_stats(start, calls, usage, errors):
    return {
        "calls": calls, "input_tokens": usage["input"], "output_tokens": usage["output"],
        "cache_read_tokens": usage["cacheRead"], "cache_write_tokens": usage["cacheWrite"],
        "total_tokens": usage["totalTokens"], "elapsed_seconds": monotonic() - start,
        "timeouts": usage["timeouts"], "parse_errors": usage["parse_errors"], "errors": errors,
    }


class PiAgentPool:
    def __init__(self, backend="magpie", hide_reason=False, timeout=90, *,
                 base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None, extra_headers: dict[str, str] | None = None):
        if backend not in (*MODELS, "custom"):
            raise ValueError("backend 应为 magpie、deepseek 或 custom")
        if backend == "custom":
            validate_custom_settings(base_url, api_key, model, extra_headers)
            model = model.strip()
        else:
            model = MODELS[backend]
        command, _ = resolve_pi_command()
        if not command:
            raise FileNotFoundError("找不到 pi，请安装 @earendil-works/pi-coding-agent")
        if os.name == "nt" and Path(command[0]).suffix.lower() in (".cmd", ".bat"):
            # npm 的批处理会把参数再次交给 cmd 解析。优先直接用它对应的 node 和 JS。
            cli, node = _cli_in(Path(command[0]).parent), _node_path(command)
            if cli and node:
                command = [node, str(cli)]
            elif re.search(r'[%!^&|<>()"]', model):
                raise ValueError("此系统 pi 批处理无法传递该模型 ID，请使用便携运行时")
        env = os.environ.copy()
        config = None
        if backend == "deepseek":
            api_key = api_key or _deepseek_key()
            env["DEEPSEEK_API_KEY"] = api_key
        elif backend == "custom":
            config = json.dumps(_custom_config(env, base_url.strip(), api_key, model, extra_headers),
                                ensure_ascii=False)
        elif backend == "magpie":
            config = resource_path("pi_config/models.json").read_text(encoding="utf-8")
        # pi 还会写 auth.json、models-store.json，所以在临时目录使用项目配置。
        from nego_v2.runtime_paths import isolated_temp_dir
        self._profile = tempfile.TemporaryDirectory(prefix="market-pi-", dir=isolated_temp_dir())
        env["PI_CODING_AGENT_DIR"] = self._profile.name
        if config is not None:
            (Path(self._profile.name) / "models.json").write_text(config, encoding="utf-8")
        cmd = [*command, "--mode", "rpc", "--no-session", "--no-tools", "--no-extensions",
               "--no-skills", "--no-context-files", "--no-mcp", "--offline", "--provider", backend,
               "--model", model, "--thinking", "off"]
        self.backend, self.hide_reason, self.timeout = backend, hide_reason, timeout
        self.model = model
        self._cancelled = threading.Event()
        self._secrets = (api_key, *(extra_headers or {}).values())
        self._agents = {i: _PiProcess(cmd + ["--system-prompt", _system_prompt(i, hide_reason)],
                                      env, model, self._cancelled)
                        for i in ENTERPRISES}
        self._executor = ThreadPoolExecutor(max_workers=5)

    def _decide(self, item):
        agent_id, view = item
        agent = self._agents[agent_id]
        usage = Counter()
        try:
            prompt = _round_prompt(view, self.hide_reason)
            reply = agent.prompt(prompt, self.timeout, self.backend, usage)
        except (OSError, RuntimeError, ValueError) as exc:
            # 超时后的迟到消息留在旧管道，下轮会建立全新的进程和队列。
            agent.close()
            reason = "timeout" if isinstance(exc, TimeoutError) else "parse_error"
            detail = redact_credentials(str(exc), self._secrets)
        else:
            try:
                action = _parse_action(reply, self.hide_reason)
                for field in ("reason", "offer_id", "to_id", "from_id"):
                    if field in action:
                        action[field] = redact_credentials(action[field], self._secrets)
                return action, usage, None
            except ValueError as exc:
                reason, detail = "parse_error", str(exc)
        usage["timeouts" if reason == "timeout" else "parse_errors"] += 1
        return {"action": "pass", "reason": reason}, usage, detail

    def decide_round(self, views: dict[str, dict]) -> tuple[dict[str, dict], dict]:
        """返回各企业动作和本轮用量。elapsed_seconds 是五家并发的实际总耗时。"""
        start = monotonic()
        for agent_id, view in views.items():
            if view["private"]["id"] != agent_id:
                raise ValueError("视图中的私有账本与收件企业不符")
        actions, usage, errors = {}, Counter(), {}
        for i, (action, counts, error) in zip(views, self._executor.map(self._decide, views.items())):
            actions[i] = action
            usage.update(counts)
            if error:
                errors[i] = error
        return actions, _round_stats(start, len(actions), usage, errors)

    def reset_period(self):
        """清空全部私有会话。下轮按各企业的新 view 启动进程。"""
        for agent in self._agents.values():
            agent.close()

    def cancel(self):
        """唤醒等待 RPC 的工作线程，由拥有各管道的线程退出并回收子进程。"""
        self._cancelled.set()

    def close(self):
        self.cancel()
        self._executor.shutdown(wait=True)
        self.reset_period()
        self._profile.cleanup()


def _mock_price(private, direction, qty, cap):
    quota, bill, gain = _effect(private, direction, qty, 0)
    if not 0 <= quota <= private["d"]:
        return None
    if direction == "buy":
        ceiling = min(cap * qty, private["B"] - bill, gain)
        return int(ceiling * 0.7) if ceiling >= 0 else None
    floor = max(0, bill - private["B"], -gain)
    return min(cap * qty, floor + 2 * qty) if floor <= cap * qty else None


def _mock_action(view):
    private, public = view["private"], view["public"]
    rules = public["rules"]
    cap = rules["max_comp_per_unit"]
    last = public["round_idx"] == rules["max_rounds"]
    best, best_gain, counter = None, -1, None
    for offer in view["inbox"]:
        direction = "sell" if offer["direction"] == "buy" else "buy"
        qty = offer["qty"]
        quota, bill, gain = _effect(private, direction, qty, offer["comp"])
        if 0 <= quota <= private["d"] and bill <= private["B"] and gain >= 0 and gain > best_gain:
            best, best_gain = offer, gain
        price = _mock_price(private, direction, qty, cap)
        if price is not None:
            counter = dict(action="counter", offer_id=offer["offer_id"], direction=direction,
                           qty=qty, comp=price, reason="按这个总补偿可以成交。")
    if best:
        return dict(action="accept", offer_id=best["offer_id"], reason="数量和总补偿都可以接受。")
    if counter and not last:
        return counter
    if view["inbox"]:
        return dict(action="reject", offer_id=view["inbox"][0]["offer_id"], reason="当前条款无法接受。")
    if last or view["outbox"]:
        return dict(action="pass", reason="等待本轮结算。")

    # 只看自己的保产缺口和公开配额，买方向余量较高的企业询价。
    direction = "buy" if private["quota"] < private["m"] else "sell"
    peers = [i for i in public["quotas"] if i != private["id"]]
    pick = max if direction == "buy" else min
    peer = pick(peers, key=lambda i: (public["quotas"][i], i))
    price = _mock_price(private, direction, 1, cap)
    if price is None:
        return dict(action="pass", reason="当前没有可行报价。")
    reason = "需要补充保产配额。" if direction == "buy" else "有可调度配额。"
    return dict(action="offer", to_id=peer, direction=direction, qty=1, comp=price, reason=reason)


class MockAgentPool:
    def __init__(self, hide_reason=False):
        self.hide_reason = hide_reason

    def decide_round(self, views: dict[str, dict]) -> tuple[dict[str, dict], dict]:
        start = monotonic()
        actions = {i: _mock_action(view) for i, view in views.items()}
        if self.hide_reason:
            for action in actions.values():
                action.pop("reason", None)
        return actions, _round_stats(start, len(actions), Counter(), {})

    def reset_period(self):
        """离线规则只读取当前视图，没有需要跨时段保存的私有会话。"""

    def close(self):
        """离线池没有外部进程。"""
