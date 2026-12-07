"""Bounded OpenAI-compatible transport with an independent request-attempt ledger.

This module performs no filesystem writes. Credentials stay in this object only;
the caller persists sanitized on_attempt records, including failed/cancelled calls.
"""

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import http.client
import ipaddress
import json
import math
import re
import socket
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class GatewayError(RuntimeError):
    def __init__(self, code, message, attempts=None):
        self.code = code
        self.attempts = deepcopy(attempts or [])
        super().__init__(message)


def parse_json(text):
    """Accept one JSON object, optionally enclosed in a Markdown code fence."""
    value = text.strip()
    if value.startswith("```") and value.endswith("```"):
        value = value.partition("\n")[2].rsplit("```", 1)[0].strip()
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("模型结果须为 JSON 对象")
    return result


def _decimal(value):
    if isinstance(value, bool):
        raise ValueError("invalid amount")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid amount") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("invalid amount")
    return result


def _tokens(value):
    return value if type(value) is int and value >= 0 else None


def _usage(payload):
    raw = payload.get("usage") if isinstance(payload, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    details = raw.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    return {
        "input_tokens": _tokens(raw.get("prompt_tokens", raw.get("input_tokens"))),
        "output_tokens": _tokens(raw.get("completion_tokens", raw.get("output_tokens"))),
        "cache_read_tokens": _tokens(details.get("cached_tokens", raw.get("cache_read_tokens"))),
        "cache_write_tokens": _tokens(raw.get("cache_write_tokens")),
        "total_tokens": _tokens(raw.get("total_tokens")),
    }


def _cost(payload, usage, pricing):
    confirmed = payload.get("cost") if isinstance(payload, dict) else None
    if isinstance(confirmed, dict) and confirmed.get("source") and confirmed.get("currency"):
        try:
            amount = _decimal(confirmed["amount"])
            return dict(cost_status="confirmed", amount=str(amount), currency=str(confirmed["currency"]),
                        cost_reason=None, pricing_version=str(confirmed.get("version", "server")),
                        cost_source=str(confirmed["source"]))
        except (ValueError, KeyError):
            pass
    unknown = dict(cost_status="unknown", amount=None, currency=pricing.get("currency"),
                   pricing_version=pricing.get("version"), cost_source=None)
    if usage["input_tokens"] is None or usage["output_tokens"] is None:
        return dict(unknown, cost_reason="missing_usage")
    if not all(key in pricing for key in ("input_per_million", "output_per_million", "currency", "version")):
        return dict(unknown, cost_reason="missing_price")
    try:
        input_rate = _decimal(pricing["input_per_million"])
        output_rate = _decimal(pricing["output_per_million"])
        cached = usage["cache_read_tokens"]
        if cached is not None and cached > usage["input_tokens"]:
            return dict(unknown, cost_reason="inconsistent_usage")
        # Discounted cached pricing requires a reported cache split. No invented zero.
        if "cached_input_per_million" in pricing and cached is None:
            return dict(unknown, cost_reason="missing_cache_usage")
        cached = cached or 0
        cached_rate = _decimal(pricing.get("cached_input_per_million", input_rate))
        amount = ((usage["input_tokens"] - cached) * input_rate + cached * cached_rate
                  + usage["output_tokens"] * output_rate) / Decimal(1000000)
        return dict(cost_status="estimated", amount=str(amount), currency=pricing["currency"],
                    pricing_version=pricing["version"], cost_source="configured_token_prices", cost_reason=None)
    except ValueError:
        return dict(unknown, cost_reason="invalid_price")


def summarize_costs(attempts):
    """Count each attempt once; a final record replaces its earlier started record."""
    unique = {row["call_attempt_id"]: row for row in attempts}
    currencies = {}
    unknown = 0
    owners = {}
    for row in unique.values():
        key = f"{row.get('owner_kind', 'unknown')}:{row.get('owner_id') or 'unknown'}"
        owner = owners.setdefault(key, {"attempts": 0, "unknown": 0})
        owner["attempts"] += 1
        status, amount = row.get("cost_status"), row.get("amount")
        if status not in ("confirmed", "estimated") or amount is None:
            unknown += 1
            owner["unknown"] += 1
            continue
        currency = row.get("currency") or "unknown"
        sums = currencies.setdefault(currency, {"confirmed": Decimal(0), "estimated": Decimal(0)})
        sums[status] += _decimal(amount)
    return {
        "attempts": len(unique), "unknown_attempts": unknown,
        "known_attempts": len(unique) - unknown,
        "coverage": "no_calls" if not unique else ("partial" if unknown else "complete"),
        "currencies": {unit: {status: str(value) for status, value in sums.items()}
                       for unit, sums in currencies.items()},
        "owners": owners,
        "zero_calls_amount": "0" if not unique else None,
    }


class Gateway:
    def __init__(self, config, *, validate_only=False):
        self.config = deepcopy(config)
        raw_url = self.config.get("base_url", "")
        if not isinstance(raw_url,str) or any(char.isspace() for char in raw_url) or any(ord(char)<32 for char in raw_url):
            raise GatewayError("invalid_connection", "Base URL 须为不含空白或控制字符的地址")
        try:
            self.url = urlsplit(raw_url)
            port = self.url.port
        except ValueError as exc:
            raise GatewayError("invalid_connection", "模型连接地址无效") from exc
        if (self.url.scheme not in ("http", "https") or not self.url.hostname
                or self.url.username is not None or self.url.password is not None
                or self.url.query or self.url.fragment or port == 0):
            raise GatewayError("invalid_connection", "Base URL 须为不含凭据、查询串的 HTTP(S) 地址")
        hostname = self.url.hostname.lower()
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = hostname == "localhost"
        self.local = loopback
        if not loopback and self.url.scheme != "https":
            raise GatewayError("invalid_connection", "外部模型地址必须使用 HTTPS；HTTP 仅允许本机回环服务")
        if self.url.path.rstrip("/").endswith("/chat/completions"):
            raise GatewayError("invalid_connection", "Base URL 不应包含 /chat/completions；系统会追加该请求端点")
        if self.config.get("protocol", "openai_chat_completions") != "openai_chat_completions":
            raise GatewayError("unsupported_protocol", "尚未支持此协议；当前支持 OpenAI-compatible Chat Completions")
        self.fake_gateway = self.config.get("fake_gateway") is True
        if self.fake_gateway and not loopback:
            raise GatewayError("invalid_connection", "假网关验证只允许明确的本机回环地址")
        self.timeout = self.config.get("timeout_s", 10)
        self.retries = self.config.get("retries", 1)
        self.max_calls = self.config.get("max_calls", 100 if self.fake_gateway else None)
        if (isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float))
                or not math.isfinite(self.timeout) or not 0 < self.timeout <= 120 or type(self.retries) is not int
                or not 0 <= self.retries <= 5 or type(self.max_calls) is not int or self.max_calls <= 0):
            raise GatewayError("invalid_limits", "请明确设置正调用预算、0—5 次重试和 0—120 秒超时")
        self.auth_mode = self.config.get("auth_mode", "api_key")
        if self.auth_mode not in ("api_key", "local_none") or (self.auth_mode == "local_none" and not loopback):
            raise GatewayError("invalid_auth_mode", "本机无鉴权模式仅允许明确选择的回环服务")
        if self.fake_gateway and self.config.get("live_enabled") is True:
            raise GatewayError("invalid_connection", "假网关与真实调用不能同时启用")
        if 'live_enabled' in self.config and type(self.config['live_enabled']) is not bool:
            raise GatewayError('invalid_connection','真实调用启用选择须为布尔值')
        if not validate_only:
            self.check_ready()
        api_key = self.config.get("api_key")
        if api_key is not None and (not isinstance(api_key, str) or any(c in api_key for c in "\r\n\0")):
            raise GatewayError("invalid_connection", "API Key 须为单行文本")
        if api_key is not None:
            try:api_key.encode('latin-1')
            except UnicodeEncodeError:raise GatewayError('invalid_connection','API Key 包含HTTP请求头不支持的字符') from None
        if not isinstance(self.config.get("model"), str) or not self.config["model"].strip():
            raise GatewayError("invalid_connection", "请填写模型名称")
        headers = self.config.get("extra_headers", {})
        if not isinstance(headers, dict):
            raise GatewayError("invalid_connection", "额外请求头须为对象")
        seen_headers = set()
        for name, value in headers.items():
            if (not isinstance(name, str) or not isinstance(value, str)
                    or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                    or any(char in name + value for char in "\r\n\0")
                    or name.lower() in ("host", "content-length", "connection", "content-type", "transfer-encoding")
                    or (self.auth_mode == "local_none" and name.lower() == "authorization")
                    or name.lower() in seen_headers):
                raise GatewayError("invalid_connection", "非法额外请求头")
            seen_headers.add(name.lower())
            try:value.encode('latin-1')
            except UnicodeEncodeError:raise GatewayError('invalid_connection','额外请求头包含HTTP不支持的字符') from None
        self._secrets = [str(value) for value in (self.config.get("api_key"), *headers.values()) if value]
        self.pricing = self.config.get("pricing") or {}
        if not isinstance(self.pricing, dict):
            raise GatewayError("invalid_connection", "计价设置须为对象")
        self.max_cost = _decimal(self.config["max_cost"]) if self.config.get("max_cost") is not None else None
        self._calls = 0
        self._known_cost = Decimal(0)
        self._lock = threading.Lock()

    def check_ready(self):
        if not self.fake_gateway and (self.config.get("live_enabled") is not True or
                (self.auth_mode != "local_none" and not self.config.get("api_key"))):
            raise GatewayError("live_disabled", "真实模型需要明确启用、凭据（或本机无鉴权）和请求预算")

    def _clean(self, value):
        if isinstance(value, str):
            for secret in sorted(self._secrets, key=len, reverse=True):
                value = value.replace(secret, "[已隐藏]")
            return value
        if isinstance(value, dict):
            return {self._clean(key): self._clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._clean(item) for item in value]
        return value

    def public_config(self):
        return self._clean({key: self.config.get(key) for key in
                            ("base_url", "model", "timeout_s", "retries", "max_calls", "max_cost", "pricing", "fake_gateway",
                             "protocol", "auth_mode", "connection_id", "connection_version")})

    def _bounded_messages(self, messages):
        if not isinstance(messages, list) or not messages:
            raise GatewayError("invalid_input", "模型输入须为非空消息列表")
        if any(not isinstance(item, dict) or item.get("role") not in ("system", "user", "assistant")
               or not isinstance(item.get("content"), str) for item in messages):
            raise GatewayError("invalid_input", "消息角色无效或内容不是文本")
        maximum = min(max(int(self.config.get("context_chars", 24000)), 1000), 100000)
        # Preserve system constraints and most recent authorized messages. The exact
        # bounded input is saved in the attempt, not an unbounded hidden context.
        result, size = [], 0
        for item in reversed(messages):
            if not isinstance(item, dict) or item.get("role") not in ("system", "user", "assistant"):
                raise GatewayError("invalid_input", "消息角色无效")
            content = item.get("content")
            if not isinstance(content, str):
                raise GatewayError("invalid_input", "消息内容须为文本")
            if item["role"] == "system":
                continue
            if size + len(content) > maximum and result:
                break
            if len(content)>maximum and content.lstrip().startswith(('{','[')):
                raise GatewayError('context_budget_exceeded','完整结构化上下文超过连接字符上限；未发送HTTP，请增加明确上下文上限或减少场景规模')
            content = content[-maximum:]
            result.append({"role": item["role"], "content": content})
            size += len(content)
        result.reverse()
        systems = [{"role": "system", "content": item["content"][:8000]}
                   for item in messages if item.get("role") == "system"]
        return systems[:1] + result

    @staticmethod
    def _cancelled(cancel):
        return cancel is not None and cancel.is_set()

    def _exchange(self, body, cancel, timeout_s=None):
        if self._cancelled(cancel):
            raise GatewayError('cancelled_before_send','发送HTTP前已取消')
        cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        connection = cls(self.url.hostname, self.url.port, timeout=self.timeout if timeout_s is None else timeout_s)
        finished = threading.Event()

        def watch_cancel():
            while not finished.wait(0.03):
                if self._cancelled(cancel):
                    sock = connection.sock
                    if sock is not None:
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    connection.close()
                    return

        watcher = None
        if cancel is not None:
            watcher = threading.Thread(target=watch_cancel, name="nego-request-cancel", daemon=True)
            watcher.start()
        path = self.url.path.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   **self.config.get("extra_headers", {})}
        if self.config.get("api_key") and self.auth_mode != "local_none":
            headers["Authorization"] = "Bearer " + self.config["api_key"]
        try:
            if self._cancelled(cancel):
                raise GatewayError('cancelled_before_send','发送HTTP前已取消')
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise GatewayError("response_too_large", "模型响应超过 1 MiB 上限")
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError):
                payload = None
            return response.status, response.getheader("Retry-After"), payload
        finally:
            finished.set()
            connection.close()
            if watcher is not None:
                watcher.join(timeout=0.2)

    def request(self, messages, *, owner_kind, owner_id, cycle_attempt_id=None,
                cancel=None, on_attempt=None, parse=None, reserve_attempt=None, timeout_s=None, retries=None, max_tokens=None):
        self.check_ready()
        if owner_kind not in ("negotiation", "intake", "connection_test") or not isinstance(owner_id, str) or not owner_id:
            raise GatewayError("invalid_owner", "调用须归属具体协商企业、访谈或连接测试")
        timeout = self.timeout if timeout_s is None else timeout_s
        retry_limit = self.retries if retries is None else retries
        token_limit = self.config.get('max_tokens',2048) if max_tokens is None else max_tokens
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout)
                or not 0 < timeout <= 3600 or type(retry_limit) is not int or not 0 <= retry_limit <= 8
                or type(token_limit) is not int or not 1 <= token_limit <= 16384):
            raise GatewayError('invalid_limits','调用覆盖配置须为正有限超时(至多3600秒)、0—8次重试和1—16384输出token上限')
        bounded = self._bounded_messages(messages)
        data = {"model": self.config["model"], "messages": bounded,
                "temperature": self.config.get("temperature", 0), "stream": False,
                "max_tokens": token_limit}
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        attempts = []
        request_id = uuid4().hex
        for retry in range(retry_limit + 1):
            if self._cancelled(cancel):
                raise GatewayError("cancelled", "调用已取消", attempts)
            record = self._clean(dict(
                call_attempt_id=uuid4().hex, owner_kind=owner_kind, owner_id=owner_id,
                request_id=request_id, retry_of=attempts[-1]["call_attempt_id"] if attempts else None,
                connection_id=self.config.get("connection_id"), connection_version=self.config.get("connection_version"),
                credential_epoch=self.config.get('credential_epoch'),
                agent_id=owner_id if owner_kind == "negotiation" else None,
                intake_id=owner_id if owner_kind == "intake" else None,
                cycle_attempt_id=cycle_attempt_id, model=self.config["model"],
                service=self.url._replace(query="", fragment="").geturl(),
                started_at=_now(), ended_at=None, result="requesting", retry_index=retry,
                timeout_s=timeout, max_retries=retry_limit, max_tokens=token_limit,
                context_version="bounded_messages_v1", actual_input=bounded,
                actual_output=None, input_tokens=None, output_tokens=None, cache_read_tokens=None,
                cache_write_tokens=None, total_tokens=None, amount=None, cost_status="unknown",
                cost_reason="pending", currency=self.pricing.get("currency"),
                pricing_version=self.pricing.get("version"), cost_source=None,
                ownership_status="known", code=None, http_sent=None))
            with self._lock:
                if self._calls >= self.max_calls or (self.max_cost is not None and self._known_cost >= self.max_cost):
                    raise GatewayError("call_budget_exceeded", "已达到模型请求或已知费用预算", attempts)
                # Reservation is before the request and before started notification.
                # The session store performs a serialized, durable per-run budget check.
                if reserve_attempt is not None:
                    try:
                        reserve_attempt(deepcopy(record))
                    except GatewayError as exc:
                        raise GatewayError(exc.code, str(exc), attempts + exc.attempts) from exc
                self._calls += 1
            if on_attempt:
                on_attempt(deepcopy(record))
            started = time.monotonic()
            retry_after, response_payload, parsed = None, {}, None
            try:
                status, retry_after, response_payload = self._exchange(body, cancel, timeout)
                record.update(http_status=status, http_sent=True, **_usage(response_payload))
                record.update(_cost(response_payload, record, self.pricing))
                if self._cancelled(cancel):
                    raise GatewayError("cancelled", "调用已取消")
                if status < 200 or status >= 300:
                    code = "rate_limited" if status == 429 else ("gateway_error" if status >= 500 else "http_rejected")
                    raise GatewayError(code, f"模型网关 HTTP {status}")
                if response_payload is None:
                    record['failure_stage']='response_json'
                    raise GatewayError('parse_error','HTTP响应正文不是JSON对象')
                try:
                    text = response_payload["choices"][0]["message"]["content"]
                    if not isinstance(text, str):
                        raise ValueError("not text")
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    record['failure_stage']='response_text'
                    raise GatewayError('parse_error','服务返回中缺少文本消息') from exc
                try:
                    record["actual_output"] = self._clean(text[:32000])
                    parsed = self._clean((parse or parse_json)(text))
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    record['failure_stage']='action_format'
                    raise GatewayError("parse_error", "模型响应未通过结构化字段校验") from exc
                record.update(result="success", code=None)
            except (TimeoutError, socket.timeout):
                record.update(result="failed", code="request_timeout")
            except GatewayError as exc:
                cancelled=exc.code in ('cancelled','cancelled_before_send')
                record.update(result="cancelled" if cancelled else "failed", code='cancelled' if cancelled else exc.code)
                if exc.code=='cancelled_before_send':
                    record.update(http_sent=False,cost_status='not_sent',amount=None,cost_reason='cancelled_before_http')
                if exc.code == 'credential_in_model_output':
                    record['actual_output'] = None
                    record['output_omitted_reason'] = 'structured_credential_fields_rejected'
            except (OSError, http.client.HTTPException):
                code = "cancelled" if self._cancelled(cancel) else "transport_error"
                record.update(result="cancelled" if code == "cancelled" else "failed", code=code)
            finally:
                record.update(ended_at=_now(), elapsed_ms=round((time.monotonic() - started) * 1000, 3))
                if record["cost_reason"] == "pending":
                    record.update(_cost(response_payload, record, self.pricing))
                record = self._clean(record)
                attempts.append(deepcopy(record))
                if record["amount"] is not None and record["currency"] == self.pricing.get("currency"):
                    with self._lock:
                        self._known_cost += _decimal(record["amount"])
                if on_attempt:
                    on_attempt(deepcopy(record))
            if record["result"] == "success":
                return parsed, {"attempts": attempts, "usage": _usage(response_payload),
                                "costs": summarize_costs(attempts)}
            code = record["code"]
            retryable = code in ("rate_limited", "gateway_error", "request_timeout", "transport_error")
            if not retryable or retry == retry_limit:
                raise GatewayError(code, {"parse_error": "模型结构化提取失败，已保留草稿", "cancelled": "调用已取消",
                                          "request_timeout": "模型请求超时"}.get(code, "模型请求失败"), attempts)
            try:
                wait = min(max(float(retry_after), 0), 5) if retry_after else min(0.1 * (2 ** retry), 2)
            except ValueError:
                wait = min(0.1 * (2 ** retry), 2)
            if cancel is not None:
                if cancel.wait(wait):
                    raise GatewayError("cancelled", "重试已取消", attempts)
            else:
                time.sleep(wait)
        raise AssertionError("unreachable")
