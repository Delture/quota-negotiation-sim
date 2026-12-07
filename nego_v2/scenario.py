"""Versioned v2 scenario input. Normalization never writes files or starts a run."""

from copy import deepcopy
import csv
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
import hashlib
import io
import json
import math
import re


SCHEMA_VERSION = "2"
MODEL_VERSION = "piecewise_v2"
PROTOCOL_VERSION = "continuous_v2"
ENHANCED_PROTOCOL_VERSION = "continuous_v2.1"
DECIMAL_FIELDS = ("a", "b", "h", "B")


def credential_fields(value, path='$'):
    """Reject credential containers before raw input is saved as provenance."""
    found=[]
    if isinstance(value,dict):
        for key,child in value.items():
            normalized=re.sub(r'[\s_-]+','',str(key).lower())
            if normalized in ('apikey','authorization','extraheaders','password','accesstoken','refreshtoken','secret','token'):
                found.append(path+'.'+str(key))
            else:
                found.extend(credential_fields(child,path+'.'+str(key)))
    elif isinstance(value,list):
        for index,child in enumerate(value):found.extend(credential_fields(child,f'{path}[{index}]'))
    return found


class ValidationError(ValueError):
    """Machine-readable field errors, suitable for import preview and HTTP 400."""

    def __init__(self, errors):
        self.errors = errors
        super().__init__("；".join(f"{e['path']}: {e['message']}" for e in errors))


def decimal_text(value, precision=2, *, quantize=False):
    """Validate Decimal text without a binary-float hop; optional explicit rounding."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("金额和效用参数须为十进制字符串（不接受浮点数）")
    try:
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError("数值必须有限")
        if abs(number) > Decimal("1000000000000"):
            raise ValueError("数值绝对值不能超过 1000000000000")
        step = Decimal(1).scaleb(-precision)
        with localcontext() as ctx:
            ctx.prec = 50
            rounded = number.quantize(step, rounding=ROUND_HALF_EVEN)
        if not quantize and number.as_tuple().exponent < -precision:
            raise ValueError(f"超出 {precision} 位小数；请明确选择 ROUND_HALF_EVEN 量化后再导入")
        return format(rounded, f".{precision}f")
    except InvalidOperation as exc:
        raise ValueError("不是有效十进制数值") from exc


def canonical_hash(config):
    """Hash semantic configuration; agent input order is not settlement order."""
    payload = deepcopy(config)
    payload.pop("config_hash", None)
    payload["agents"] = sorted(payload.get("agents", []), key=lambda agent: agent["id"])
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def normalize(raw, draft=False):
    """Return a fully independent canonical configuration or structured errors.

    Accepts the published 6.1 draft format as well as the compact v2 API format.
    Soft production targets may exceed supply; only allocated quota must conserve.
    """
    if not isinstance(raw, dict):
        raise ValidationError([dict(path="$", value=raw, code="invalid_format",
                                    message="场景须为 JSON 对象", suggestion="导入完整场景对象", line=None)])
    if raw.get('model_version') == 'electricity_single_slot_v1':
        from nego_v2.electricity import normalize as normalize_electricity
        return normalize_electricity(raw, draft=draft)
    src = deepcopy(raw)
    errors = []
    sensitive=credential_fields(src)
    if sensitive:
        raise ValidationError([dict(path=path,value='[sensitive field omitted]',code='credential_in_config',
                                    message='凭据只能通过本次模型连接提交，不能保存在场景或来源中',suggestion='移除凭据字段后重新导入',line=None) for path in sensitive])

    def error(path, value, message, code="invalid_format", suggestion="修正该字段后重新预览"):
        errors.append(dict(path=path, value=value, code=code, message=message,
                           suggestion=suggestion, line=None))

    def obj(value, path):
        if not isinstance(value, dict):
            error(path, value, "须为对象")
            return {}
        return value

    def text(value, path, default=None, max_length=200):
        if value is None and default is not None:
            value = default
        if not isinstance(value, str) or not value.strip() or len(value) > max_length:
            error(path, value, f"须为 1—{max_length} 字的非空文本")
            return ""
        return value.strip()

    def integer(value, path, lower=0, upper=1000000000):
        if type(value) is not int or not lower <= value <= upper:
            error(path, value, f"须为 {lower}—{upper} 的整数")
            return lower
        return value

    resource = obj(src.get("resource", {}), "resource")
    money = obj(src.get("money", {}), "money")
    rules = obj(src.get("rules", {}), "rules")
    precision = integer(money.get("precision", money.get("decimal_places", 2)), "money.precision", 0, 8)

    def decimal(value, path, nonnegative=True):
        try:
            result = decimal_text(value, precision)
            if nonnegative and Decimal(result) < 0:
                raise ValueError("数值不能为负")
            return result
        except (ValueError, TypeError) as exc:
            error(path, value, str(exc), code="invalid_number")
            return decimal_text(0, precision)

    schema = src.get("schema_version", "2")
    if schema not in ("2", "2.0"):
        error("schema_version", schema, "仅支持 v2 场景；旧记录请使用 legacy_v1 读取入口")
    model = src.get("model_version", MODEL_VERSION)
    if model not in (MODEL_VERSION, "piecewise_linear_v1"):
        error("model_version", model, "不支持的效用模型版本")
    protocol = src.get("protocol_version", rules.get("protocol", PROTOCOL_VERSION))
    if protocol not in (PROTOCOL_VERSION, ENHANCED_PROTOCOL_VERSION, "synchronous_bilateral_v2"):
        error("protocol_version", protocol, "v2 引擎仅支持连续双边协议；旧五轮协议保留原入口")
    if rules.get("individual_rationality", "per_trade") != "per_trade":
        error("rules.individual_rationality", rules.get("individual_rationality"), "本版本要求逐笔个体理性")
    result = {
        "id": text(src.get("id", src.get("scenario_id")), "id", "custom_scenario"),
        "name": text(src.get("name"), "name", "自定义配额场景"),
        "schema_version": SCHEMA_VERSION,
        "protocol_version": ENHANCED_PROTOCOL_VERSION if protocol == ENHANCED_PROTOCOL_VERSION else PROTOCOL_VERSION,
        "model_version": MODEL_VERSION,
        "resource": {
            "id": text(resource.get("id"), "resource.id", "quota"),
            "unit": text(resource.get("unit"), "resource.unit", "配额单位"),
            "delivery_slot": text(resource.get("delivery_slot"), "resource.delivery_slot", "slot_1"),
            "total_supply": integer(resource.get("total_supply", src.get("total_supply", 0)), "resource.total_supply"),
        },
        "money": {
            "unit": text(money.get("unit"), "money.unit", "模型积分"),
            "precision": precision,
            "base_fee": decimal(money.get("base_fee", rules.get("base_fee", "2")), "money.base_fee"),
            "max_comp_per_unit": decimal(money.get("max_comp_per_unit", rules.get("max_compensation_per_unit", "20")), "money.max_comp_per_unit"),
        },
        "utility_unit": text(src.get("utility_unit"), "utility_unit", "模型积分"),
        "agents": [],
    }
    agents = src.get("agents", [])
    if not isinstance(agents, list):
        error("agents", agents, "企业参数须为数组")
        agents = []
    if not agents and not draft:
        error("agents", agents, "启动至少需要 1 家企业；空企业列表只可保存草稿", code="empty_agents")
    if len(agents) > 1000:
        error("agents", len(agents), "首期最多接受 1000 家；已验证容量另见负载报告")
    seen = set()
    for idx, raw_agent in enumerate(agents):
        path = f"agents[{idx}]"
        agent = obj(raw_agent, path)
        parameters = obj(agent.get("private_parameters", {}), path + ".private_parameters")
        merged = {**parameters, **agent}
        aid = text(agent.get("id"), path + ".id", max_length=80)
        if aid in seen:
            error(path + ".id", aid, "企业 ID 重复", code="duplicate_id")
        seen.add(aid)
        if aid and (any(ord(c) < 32 for c in aid) or any(c in aid for c in "/\\?#")):
            error(path + ".id", aid, "企业 ID 不得包含控制字符、斜线、问号或井号")
        row = {
            "id": aid, "name": text(agent.get("name"), path + ".name", aid or "未命名企业", max_length=500),
            "d": integer(merged.get("d"), path + ".d", upper=1000000),
            "m": integer(merged.get("m"), path + ".m", upper=1000000),
            "initial_quota": integer(merged.get("initial_quota"), path + ".initial_quota", upper=1000000),
        }
        for key in DECIMAL_FIELDS:
            row[key] = decimal(merged.get(key), path + "." + key)
        if row["m"] > row["d"]:
            error(path + ".m", merged.get("m"), "软保产线 m 不能超过需求 d", code="invalid_range")
        if row["initial_quota"] > row["d"]:
            error(path + ".initial_quota", merged.get("initial_quota"), "初始配额不能超过需求 d", code="invalid_range")
        if Decimal(row["a"]) + Decimal(row["h"]) < Decimal(row["b"]):
            error(path + ".b", merged.get("b"), "该分段凹效用模型要求 b ≤ a+h", code="model_assumption")
        initial_bill = Decimal(result["money"]["base_fee"]) * row["initial_quota"]
        if initial_bill > Decimal(row["B"]):
            error(path + ".B", merged.get("B"), f"初始模型账单 {initial_bill} 超过预算", code="initial_budget_exceeded")
        policy = obj(agent.get("policy", {"kind": "rule"}), path + ".policy")
        kind = policy.get("kind", "rule")
        if kind not in ("rule", "rule_concession", "hybrid", "mock", "model", "pi", "scripted", "manual"):
            error(path + ".policy.kind", kind, "策略须为 rule、rule_concession、hybrid、mock、model、pi、scripted 或 manual")
        row["policy"] = deepcopy(policy)
        row["policy"]["kind"] = kind
        if kind in ('rule_concession','hybrid'):
            expected = 'rule_concession_v1' if kind == 'rule_concession' else 'hybrid_choice_v1'
            if policy.get('strategy_version',expected) != expected:
                error(path+'.policy.strategy_version',policy.get('strategy_version'),'不支持的策略版本')
            row['policy']['strategy_version'] = expected
            row['policy']['candidate_version'] = 'own_candidates_v1'
            if policy.get('beta',1) not in (0.5,1,2,'0.5','1','2'):
                error(path+'.policy.beta',policy.get('beta'),'让步档位只允许0.5、1、2')
            try:
                from nego_v2.concession import _settings
                settings=policy.get('settings',{})
                if not isinstance(settings,dict): raise ValueError('策略settings须为对象')
                _settings({**settings,**({'beta':policy['beta']} if 'beta' in policy else {})})
            except (ValueError,TypeError,InvalidOperation) as exc:
                error(path+'.policy.settings',policy.get('settings',{}),str(exc))
        # A configuration must never become a credential store.
        if any(key.lower() in ("api_key", "apikey", "authorization", "extra_headers", "password", "token") for key in policy):
            error(path + ".policy", "[sensitive fields]", "策略配置只保存连接引用；凭据须由会话内存提供", code="credential_in_config")
        if "style" in merged:
            row["style"] = text(merged["style"], path + ".style", max_length=2000)
        if "sources" in agent:
            row["sources"] = deepcopy(agent["sources"])
        result["agents"].append(row)
    allocation = sum(agent["initial_quota"] for agent in result["agents"])
    supply = result["resource"]["total_supply"]
    pool_value = resource.get("public_pool", src.get("public_pool", max(0, supply - allocation)))
    pool = integer(pool_value, "resource.public_pool")
    result["resource"]["public_pool"] = pool
    if allocation + pool != supply:
        error("resource.total_supply", supply,
              f"初始配额合计 {allocation} + 公共池 {pool} 必须等于供给 {supply}", code="supply_mismatch")
    raw_run = obj(src.get("run", src.get("execution", {})), "run")
    limit = raw_run.get("cycle_limit", raw_run.get("max_cycles"))
    if limit is not None:
        limit = integer(limit, "run.cycle_limit", 1, 10000000)
    timeout = raw_run.get("timeout_s", raw_run.get("request_timeout_seconds", 10))
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        error("run.timeout_s", timeout, "超时须为 0—120 秒之间的有限正数")
        timeout = 10
    result["run"] = {
        "concurrency": integer(raw_run.get("concurrency", raw_run.get("max_concurrency", 4)), "run.concurrency", 1, 256),
        "offer_ttl": integer(raw_run.get("offer_ttl", rules.get("offer_lifetime_cycles", 1)), "run.offer_ttl", 1, 10000),
        "cycle_limit": limit,
        "interval_ms": integer(raw_run.get("interval_ms", 200), "run.interval_ms", 0, 60000),
        "timeout_s": timeout,
        "retries": integer(raw_run.get("retries", 1), "run.retries", 0, 5),
        "max_pending_per_agent": integer(raw_run.get('max_pending_per_agent',64), 'run.max_pending_per_agent',1,256),
    }
    if result['protocol_version'] == ENHANCED_PROTOCOL_VERSION:
        result['run']['max_chain_messages'] = integer(raw_run.get('max_chain_messages',8),'run.max_chain_messages',1,64)
        result['run']['order_offset'] = integer(raw_run.get('order_offset',raw_run.get('order_seed',0)),'run.order_offset',0,1000000)
    for key in ("scenario_seed", "order_seed", "max_calls", "cost_limit", "model_cost_limit", "max_duration_s", "observation_window"):
        if key in raw_run:
            result["run"][key] = deepcopy(raw_run[key])
    if raw_run.get('max_calls') is not None:
        result['run']['max_calls'] = integer(raw_run['max_calls'], 'run.max_calls', 0, 10000000)
    if raw_run.get('max_duration_s') is not None:
        duration = raw_run['max_duration_s']
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            error('run.max_duration_s', duration, '运行活动时长须为有限正秒数')
    if raw_run.get('cost_limit') is not None and raw_run.get('model_cost_limit') is not None and raw_run['cost_limit'] != raw_run['model_cost_limit']:
        error('run.model_cost_limit', raw_run['model_cost_limit'], '两个调用费用限额配置互相冲突')
    for key in ('cost_limit', 'model_cost_limit'):
        if raw_run.get(key) is not None:
            cap = raw_run[key]
            if not isinstance(cap, dict) or not isinstance(cap.get('currency'), str) or not cap['currency'].strip():
                error('run.' + key, cap, '调用费用限额须为 amount 与明确 currency 的对象')
            else:
                try:
                    if not isinstance(cap.get('amount'), str) or not Decimal(cap['amount']).is_finite() or Decimal(cap['amount']) < 0:
                        raise ValueError('金额须为非负有限十进制字符串')
                except (ValueError, InvalidOperation):
                    error('run.' + key + '.amount', cap.get('amount'), '金额须为非负有限十进制字符串')
    sources = src.get("sources", [src["provenance"]] if "provenance" in src else [])
    if not isinstance(sources, list):
        error("sources", sources, "来源须为数组")
        sources = []
    result["sources"] = deepcopy(sources)
    if "intake" in src:
        result["intake"] = deepcopy(src["intake"])
    if errors:
        raise ValidationError(errors)
    # The canonical ordering is also the default settlement ordering. A reordered
    # import with the same hash must not silently create a different trajectory.
    result['agents'].sort(key=lambda agent: agent['id'])
    result["config_hash"] = canonical_hash(result)
    return result


def preview(config):
    """Describe verified inputs without implying optimization feasibility."""
    config = normalize(config, draft=not config.get("agents"))
    if config['model_version'] == 'electricity_single_slot_v1':
        from nego_v2.electricity import energy, supply_ticks, pool_ticks
        agents = config['agents']
        allocated = sum(a['initial_quota'] for a in agents)
        target = sum(a['m'] for a in agents)
        minimum = sum(a['hard_min_quota'] for a in agents)
        return dict(config=config, agent_count=len(agents), allocated_quota=allocated,
                    allocated_energy_kwh=energy(config, allocated), total_supply=config['resource']['total_supply'],
                    public_pool=config['resource']['public_pool'], soft_target_total=energy(config, target),
                    hard_minimum_total=energy(config, minimum), initial_hard_minimum_passed=True,
                    physical_shortage_lower_bound=energy(config, max(0, target - (supply_ticks(config) - pool_ticks(config)))),
                    budget_conflicts=[], sources=config['sources'], provenance=config['provenance'],
                    validation_scope='kWh格点、交付时区、初始产权、硬保底、上限、净账单预算与守恒通过；公共池保留不交易；未验证电网潮流或真实企业效果')
    agents = config["agents"]
    minimum = sum(agent["m"] for agent in agents)
    supply = config["resource"]["total_supply"]
    return {
        "config": config, "agent_count": len(agents),
        "allocated_quota": sum(agent["initial_quota"] for agent in agents),
        "public_pool": config["resource"]["public_pool"], "total_supply": supply,
        "soft_target_total": minimum, "physical_shortage_lower_bound": max(0, minimum - supply),
        "budget_conflicts": [], "sources": config["sources"],
        "validation_scope": "字段范围、初始预算和资源守恒；m 为软目标，不是硬下界；不代表已求得全局最优方案",
    }


def preset(name="cut_85", count=None):
    """Versioned synthetic presets. Five-agent parameters match the v1 source."""
    from legacy.config import ENTERPRISES, SCENARIOS

    if name in ('electricity', 'electricity_single_slot_v1'):
        from nego_v2.electricity import preset as electricity_preset
        return electricity_preset(2 if count is None else count)

    if name not in SCENARIOS and name not in ("two_firm", "synthetic", "normal", "two_firm_shortage_demo"):
        raise ValidationError([dict(path="preset", value=name, code="unknown_preset", message="未知预设",
                                    suggestion="选择 normal_100、cut_85、tight_budget_100 或 synthetic", line=None)])
    if count is None:
        count = 2 if name in ("two_firm", "two_firm_shortage_demo") else 5
    if type(count) is not int or not 1 <= count <= 1000:
        raise ValidationError([dict(path="count", value=count, code="invalid_range", message="企业数须为 1—1000 的整数",
                                    suggestion="首期验收使用 2、5、8 或规则模式100家", line=None)])
    agents = []
    if count == 5 and name in SCENARIOS:
        settings = SCENARIOS[name]
        for aid, original in ENTERPRISES.items():
            agent = {"id": aid, **deepcopy(original), "initial_quota": settings["initial_quota"], "policy": {"kind": "rule"}}
            agent["B"] = settings["budget_overrides"].get(aid, agent["B"])
            for key in DECIMAL_FIELDS:
                agent[key] = str(agent[key])
            agents.append(agent)
        supply = settings["total_supply"]
        label = {"normal_100": "常规供给100", "cut_85": "限供85", "tight_budget_100": "紧预算100"}[name]
    else:
        for idx in range(count):
            buyer = idx % 2 == 0
            aid = chr(65 + idx) if count <= 26 else f"F{idx + 1:03d}"
            agents.append({
                "id": aid, "name": ("生产企业" if buyer else "弹性企业") + f" {idx + 1}",
                "d": 20, "m": 14 if buyer else 6, "initial_quota": 10,
                "a": "12" if buyer else "6", "b": "5" if buyer else "2", "h": "5" if buyer else "0",
                "B": "100" if buyer else "60", "policy": {"kind": "rule"},
            })
        supply, label = count * 10, f"{count} 家企业合成场景"
    return normalize({
        "id": name if count == 5 else f"synthetic_{count}", "name": label,
        "schema_version": "2", "protocol_version": PROTOCOL_VERSION, "model_version": MODEL_VERSION,
        "resource": {"id": "quota", "unit": "配额单位", "delivery_slot": "slot_1", "total_supply": supply, "public_pool": 0},
        "money": {"unit": "模型积分", "precision": 2, "base_fee": "2", "max_comp_per_unit": "20"},
        "utility_unit": "模型积分", "agents": agents, "run": {},
        "sources": [{"kind": "synthetic", "source_id": "v1_2474a5b_parameters" if count == 5 and name in SCENARIOS else "two_type_v2",
                     "description": "合成实验参数，未校准为真实经营财务"}],
    })


def import_csv(text, base):
    """Import an enterprise parameter table over resource/rules from a base config."""
    if base.get('model_version') == 'electricity_single_slot_v1':
        from nego_v2.electricity import import_csv as import_energy_csv
        return import_energy_csv(text, base)
    if not isinstance(text, str):
        raise ValidationError([dict(path="$", value=None, code="invalid_format", message="CSV须为文本", suggestion="使用UTF-8 CSV", line=None)])
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    sensitive=credential_fields({key:None for key in (reader.fieldnames or [])})
    if sensitive:
        raise ValidationError([dict(path='csv.header',value='[sensitive column omitted]',code='credential_in_config',
                                    message='CSV不能含凭据列',suggestion='移除凭据列后重新导入',line=1)])
    required = {"id", "name", "d", "m", "a", "b", "h", "B", "initial_quota"}
    if reader.fieldnames is None or not required.issubset(reader.fieldnames):
        missing = sorted(required - set(reader.fieldnames or []))
        raise ValidationError([dict(path="csv.header", value=reader.fieldnames, code="missing_columns",
                                    message="缺少列：" + ", ".join(missing), suggestion="使用企业参数 CSV 样例列名", line=1)])
    raw = deepcopy(base)
    raw.pop("config_hash", None)
    raw["agents"] = []
    errors = []
    row_lines = []
    for idx, row in enumerate(reader):
        row_lines.append(reader.line_num)
        if None in row:
            errors.append(dict(path=f"agents[{idx}]", value=row[None], code="extra_columns", message="CSV该行多于表头列数",
                               suggestion="检查引号和分隔符", line=reader.line_num))
        agent = {key: row.get(key) for key in required}
        for key in ("d", "m", "initial_quota"):
            value = agent[key]
            if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
                agent[key] = int(value)
        agent["policy"] = {"kind": row.get("policy") or row.get("policy_kind") or "rule"}
        raw["agents"].append(agent)
    raw["sources"] = list(raw.get("sources", [])) + [{
        "kind": "csv", "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "row_count": len(raw["agents"]), "description": "原文件由导入服务保存；本层仅校验参数",
    }]
    try:
        result = normalize(raw)
    except ValidationError as exc:
        for error in exc.errors:
            match = re.match(r"agents\[(\d+)\]", error["path"])
            if match and int(match[1]) < len(row_lines):
                error["line"] = row_lines[int(match[1])]
            errors.append(error)
    if errors:
        raise ValidationError(errors)
    return result
