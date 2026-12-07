"""Single-delivery energy contract. External values are decimal strings in kWh.

The existing protocol uses integer quantity ticks. Explicit derived aliases are
kept in the canonical configuration; every economic rate is scaled by quantum,
never the rounded display value. This module is pure and performs no file IO.
"""
from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import io
import json
import re
from functools import wraps
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MODEL_VERSION = 'electricity_single_slot_v1'
METRICS_VERSION = 'electricity_metrics_v1'
ENCODING = 'integer_quanta_v1'
ENERGY_FIELDS = ('initial_energy', 'hard_min_energy', 'target_energy', 'max_energy')
RATE_FIELDS = ('value_before_target_per_kwh', 'value_after_target_per_kwh', 'shortfall_penalty_per_kwh')
CSV_FIELDS = ('id', 'name', *ENERGY_FIELDS, 'budget_cny', *RATE_FIELDS, 'policy_kind', 'policy_json')


def precise_decimal(function):
    """Bounded input products need up to 50 digits; isolate precision per call."""
    @wraps(function)
    def call(*args, **kwargs):
        with localcontext() as context:
            context.prec = 60
            return function(*args, **kwargs)
    return call


def active(config):
    return config.get('model_version') == MODEL_VERSION


def exact(value):
    """Plain finite decimal string, without quantization or a float conversion."""
    return format(Decimal(value), 'f')


def energy(config, ticks):
    with localcontext() as ctx:
        ctx.prec = 60
        return exact(Decimal(config['resource']['quantity_quantum']) * ticks)


def supply_ticks(config):
    return config['resource']['total_supply_quanta'] if active(config) else config['resource']['total_supply']


def pool_ticks(config):
    return config['resource']['public_pool_quanta'] if active(config) else config['resource']['public_pool']


@precise_decimal
def quantity_ticks(config, value, *, positive=True):
    if not isinstance(value, str):
        raise ValueError('quantity_kwh须为十进制字符串')
    try:
        amount = Decimal(value)
        quantum = Decimal(config['resource']['quantity_quantum'])
        if not amount.is_finite() or (amount <= 0 if positive else amount < 0) or amount > Decimal('1000000000000'):
            raise ValueError('电量须为有限的正十进制数量')
        if amount.as_tuple().exponent < -6:
            raise ValueError('电量最多允许6位小数；不能自动舍入')
        ticks = amount / quantum
        if ticks != ticks.to_integral_value():
            raise ValueError(f'电量 {value} 不是数量粒度 {quantum} kWh 的整数倍；不能自动舍入')
        if ticks > 1000000:
            raise ValueError('电量超过支持的格点数量上限')
        return int(ticks)
    except (InvalidOperation, ZeroDivisionError) as exc:
        raise ValueError('电量不是有效十进制数') from exc


def action_ticks(config, action):
    """Accept physical decimal input or the explicit internal integer protocol."""
    result = deepcopy(action)
    if not active(config) or result.get('action') not in ('offer', 'counter'):
        return result
    if 'quantity_kwh' in result:
        ticks = quantity_ticks(config, result['quantity_kwh'])
        if 'qty' in result and (type(result['qty']) is not int or result['qty'] != ticks):
            raise ValueError('qty格点数与quantity_kwh电量不一致')
        result['qty'] = ticks
    if type(result.get('qty')) is not int or not 0 < result['qty'] <= 1000000:
        raise ValueError('提供quantity_kwh十进制电量或明确的正整数qty格点数')
    return result


@precise_decimal
def term_units(config, qty, comp):
    if not active(config):
        return {}
    physical = energy(config, qty)
    return dict(quantity_kwh=physical, quantity_unit='kWh', quantity_quantum=config['resource']['quantity_quantum'],
                quantity_encoding=ENCODING, unit_price_per_kwh=exact(Decimal(comp) / Decimal(physical)) if qty else None,
                compensation_currency='CNY', resource_id=config['resource']['id'],
                delivery_slot=config['resource']['delivery_slot'], model_version=MODEL_VERSION,
                delivery_start=config['resource']['delivery_start'], delivery_end=config['resource']['delivery_end'],
                timezone=config['resource']['timezone'])


def _zone(name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Portable Windows builds may lack IANA data. These explicitly supported
        # modern fixed-offset zones do not require installing or downloading data.
        fixed = {'UTC': 0, 'Etc/UTC': 0, 'Asia/Hong_Kong': 8, 'Asia/Shanghai': 8, 'Asia/Singapore': 8}
        if name not in fixed:
            raise ValueError('本机缺少该IANA时区数据；请选择UTC或受支持的亚洲固定时区') from None
        return timezone(timedelta(hours=fixed[name]))


@precise_decimal
def normalize(raw, draft=False):
    from nego_v2.scenario import normalize as common_normalize, canonical_hash, ValidationError, credential_fields
    src = deepcopy(raw)
    errors = []

    def error(path, value, message, code='invalid_format'):
        errors.append(dict(path=path, value=value, code=code, message=message,
                           suggestion='按电量模板修正；不执行静默换算或舍入', line=None))

    secrets = credential_fields(src)
    if secrets:
        raise ValidationError([dict(path=p, value='[sensitive field omitted]', code='credential_in_config',
                                   message='场景与来源不得包含凭据', suggestion='通过内存连接提供', line=None) for p in secrets])

    def obj(value, path):
        if not isinstance(value, dict):
            error(path, value, '须为对象')
            return {}
        return value

    def dec(value, path, precision=8, positive=False):
        try:
            if not isinstance(value, str):
                raise ValueError('须为十进制字符串，不能使用浮点数或整数JSON值')
            result = Decimal(value)
            if not result.is_finite() or result < 0 or (positive and result == 0) or result > Decimal('1000000000000'):
                raise ValueError('须为范围内的有限非负数' if not positive else '须为范围内的有限正数')
            if result.as_tuple().exponent < -precision:
                raise ValueError(f'最多允许{precision}位小数；不能自动舍入')
            return result
        except (InvalidOperation, ValueError) as exc:
            error(path, value, str(exc), 'invalid_number')
            return Decimal(1) if positive else Decimal(0)

    resource = obj(src.get('resource'), 'resource')
    money = obj(src.get('money'), 'money')
    quantum = dec(resource.get('quantity_quantum', '0.1'), 'resource.quantity_quantum', 6, True)

    def quantity(value, path):
        amount = dec(value, path, 6)
        ticks = amount / quantum
        if ticks != ticks.to_integral_value():
            error(path, value, f'{value} 不是 {quantum} kWh 的整数倍', 'quantity_off_grid')
            return amount, 0
        if ticks > 1000000:
            error(path, value, '单个电量字段最多支持1000000个格点', 'quantity_too_large')
            return amount, 0
        return amount, int(ticks)

    if resource.get('kind') != 'electricity_energy':
        error('resource.kind', resource.get('kind'), '资源类型必须为electricity_energy')
    if src.get('protocol_version', 'continuous_v2.1') != 'continuous_v2.1':
        error('protocol_version', src.get('protocol_version'), '电量v1要求continuous_v2.1统一最新账本检查，不自动转换其他协议')
    if resource.get('unit') != 'kWh':
        error('resource.unit', resource.get('unit'), '本版本仅接受kWh窗口电量，不能将kW或累计电表读数直接导入', 'invalid_unit')
    if money.get('currency') != 'CNY':
        error('money.currency', money.get('currency'), '本版本使用CNY')
    if money.get('unit', 'CNY') != 'CNY' or src.get('utility_unit', 'CNY') != 'CNY':
        error('money.unit/utility_unit', [money.get('unit'), src.get('utility_unit')], '电量模型金额及方案评价必须为CNY')
    if money.get('budget_basis', 'net_bill') != 'net_bill':
        error('money.budget_basis', money.get('budget_basis'), '本版本预算为net_bill预计净账单，不能冒充现金支付限额')
    if money.get('compensation_precision', 2) != 2:
        error('money.compensation_precision', money.get('compensation_precision'), '本版本交易补偿按分结算，固定两位小数')
    starts = {}
    try:
        tz_name = resource.get('timezone')
        if not isinstance(tz_name, str) or not tz_name:
            raise ValueError('必须提供明确的IANA时区')
        zone = _zone(tz_name)
        for key in ('delivery_start', 'delivery_end'):
            stamp = resource.get(key)
            if not isinstance(stamp, str):
                raise ValueError(f'{key}须为带UTC偏移的ISO8601时间')
            if re.search(r'[.,]\d{7,}', stamp):
                raise ValueError(f'{key}最多允许微秒精度，不能截断时间输入')
            dt = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if dt.tzinfo is None or dt.utcoffset() != dt.astimezone(zone).utcoffset():
                raise ValueError(f'{key}必须带与timezone一致的UTC偏移')
            # The portable fallback is intentionally scoped to modern dates.
            if dt.year < 2000:
                raise ValueError('本版本交付时间须不早于2000年')
            starts[key] = dt
        delta = starts['delivery_end'].astimezone(timezone.utc) - starts['delivery_start'].astimezone(timezone.utc)
        duration = Decimal(delta.days * 86400 + delta.seconds) + Decimal(delta.microseconds) / 1000000
        if duration <= 0:
            raise ValueError('交付结束必须晚于开始')
    except (ValueError, TypeError) as exc:
        error('resource.delivery_slot', {k: resource.get(k) for k in ('delivery_start', 'delivery_end', 'timezone')}, str(exc), 'invalid_delivery_window')
        duration = 0
    supply, supply_n = quantity(resource.get('total_supply'), 'resource.total_supply')
    pool, pool_n = quantity(resource.get('public_pool', '0'), 'resource.public_pool')
    base = dec(money.get('base_price_per_kwh'), 'money.base_price_per_kwh')
    cap = dec(money.get('max_compensation_per_kwh'), 'money.max_compensation_per_kwh')
    raw_agents = src.get('agents')
    if not isinstance(raw_agents, list):
        error('agents', raw_agents, '企业须为数组')
        raw_agents = []
    converted, physical_rows = [], []
    for index, item in enumerate(raw_agents):
        path = f'agents[{index}]'
        agent = obj(item, path)
        values = {key: quantity(agent.get(key), path + '.' + key) for key in ENERGY_FIELDS}
        budget = dec(agent.get('budget_cny'), path + '.budget_cny', 2)
        rates = {key: dec(agent.get(key), path + '.' + key) for key in RATE_FIELDS}
        initial, minimum, target, maximum = (values[key][0] for key in ENERGY_FIELDS)
        if not minimum <= target <= maximum:
            error(path + '.hard_min_energy', agent.get('hard_min_energy'), '必须满足硬保底≤软目标≤上限', 'invalid_hard_boundary')
        if not minimum <= initial <= maximum:
            error(path + '.initial_energy', agent.get('initial_energy'), f'初始产权必须位于硬保底{minimum}和上限{maximum}之间', 'initial_hard_boundary')
        if base * initial > budget:
            error(path + '.budget_cny', agent.get('budget_cny'), f'初始基础电费{base * initial}元超过预算{budget}元，缺口{base * initial - budget}元', 'initial_budget_exceeded')
        if rates[RATE_FIELDS[1]] > rates[RATE_FIELDS[0]] + rates[RATE_FIELDS[2]]:
            error(path + '.' + RATE_FIELDS[1], agent.get(RATE_FIELDS[1]), '分段凹性要求b≤a+h', 'model_assumption')
        common = dict(id=agent.get('id'), name=agent.get('name'), d=values['max_energy'][1], m=values['target_energy'][1],
                      initial_quota=values['initial_energy'][1], a='0', b='0', h='0', B=exact(budget),
                      policy=deepcopy(agent.get('policy', {'kind': 'rule_concession'})))
        if 'style' in agent:
            common['style'] = agent['style']
        if 'sources' in agent:
            common['sources'] = deepcopy(agent['sources'])
        converted.append(common)
        physical_rows.append({**{k: exact(v[0]) for k, v in values.items()}, **{k: exact(v) for k, v in rates.items()},
                              'budget_cny': exact(budget), 'hard_min_quota': values['hard_min_energy'][1],
                              'a': exact(rates[RATE_FIELDS[0]] * quantum), 'b': exact(rates[RATE_FIELDS[1]] * quantum),
                              'h': exact(rates[RATE_FIELDS[2]] * quantum)})
    if sum(a['initial_quota'] for a in converted) + pool_n != supply_n:
        error('resource.total_supply', resource.get('total_supply'), '初始产权合计+冻结保留电量必须等于总供给', 'supply_mismatch')
    provenance = obj(src.get('provenance'), 'provenance')
    if provenance.get('source_kind') not in ('synthetic', 'measured', 'forecast', 'estimated', 'mixed'):
        error('provenance.source_kind', provenance.get('source_kind'), '明确标记synthetic/measured/forecast/estimated/mixed')
    for key in ('source_name', 'source_version'):
        if not isinstance(provenance.get(key), str) or not provenance[key].strip():
            error('provenance.' + key, provenance.get(key), '须提供非空来源名称和版本')
    if type(provenance.get('economic_parameters_calibrated')) is not bool:
        error('provenance.economic_parameters_calibrated', provenance.get('economic_parameters_calibrated'), '必须明确经济参数是否经过校准')
    if not isinstance(provenance.get('field_sources'), dict) or not provenance.get('field_sources'):
        error('provenance.field_sources', provenance.get('field_sources'), '必须提供字段或字段组来源与实测/预测/估计/假设身份')
    elif any(not isinstance(v, dict) or v.get('status') not in ('measured', 'forecast', 'estimated', 'assumed') for v in provenance['field_sources'].values()):
        error('provenance.field_sources', provenance.get('field_sources'), '每项来源须有status=measured/forecast/estimated/assumed')
    if provenance.get('source_kind') == 'synthetic' and provenance.get('economic_parameters_calibrated') is True:
        error('provenance.economic_parameters_calibrated', True, '合成演示参数不能标记为已实测校准')
    if errors:
        raise ValidationError(errors)
    # Reuse only shared identity/policy/run validation; zero placeholders prevent
    # the legacy monetary precision from rounding the new economic parameters.
    common_raw = {**src, 'model_version': 'piecewise_v2', 'protocol_version': 'continuous_v2.1',
                  'resource': {'id': resource.get('id', 'electricity'), 'unit': 'kWh',
                               'delivery_slot': resource.get('delivery_slot') or resource['delivery_start'] + '/' + resource['delivery_end'],
                               'total_supply': supply_n, 'public_pool': pool_n},
                  'money': {'unit': 'CNY', 'precision': 2, 'base_fee': '0', 'max_comp_per_unit': '0'},
                  'utility_unit': 'CNY', 'agents': converted}
    common_raw.pop('provenance', None)
    result = common_normalize(common_raw, draft=draft)
    by_id = {a['id']: extra for a, extra in zip(converted, physical_rows)}
    for agent in result['agents']:
        agent.update(by_id[agent['id']])
        agent['B'] = agent['budget_cny']
    result.update(model_version=MODEL_VERSION, provenance=deepcopy(provenance), quantity_encoding=ENCODING)
    result['resource'].update(kind='electricity_energy', quantity_quantum=exact(quantum),
                             total_supply=exact(supply), public_pool=exact(pool),
                             total_supply_quanta=supply_n, public_pool_quanta=pool_n,
                             delivery_start=starts['delivery_start'].isoformat(), delivery_end=starts['delivery_end'].isoformat(),
                             timezone=tz_name, duration_hours=exact(duration / 3600),
                             public_pool_policy='reserved_not_tradable')
    result['money'].update(currency='CNY', compensation_precision=2, budget_basis='net_bill',
                           base_price_per_kwh=exact(base), max_compensation_per_kwh=exact(cap),
                           base_fee=exact(base * quantum), max_comp_per_unit=exact(cap * quantum),
                           accounting='current_allocation_base_fee_plus_paid_minus_received',
                           initial_purchase_cost='not_additionally_charged')
    result['config_hash'] = canonical_hash(result)
    return result


def external(config):
    """Lossless public scenario file, without internal compatibility aliases."""
    result = deepcopy(config)
    result.pop('config_hash', None)
    result.pop('quantity_encoding', None)
    for key in ('total_supply_quanta', 'public_pool_quanta', 'duration_hours', 'public_pool_policy'):
        result['resource'].pop(key, None)
    for key in ('base_fee', 'max_comp_per_unit', 'precision', 'unit', 'accounting', 'initial_purchase_cost'):
        result['money'].pop(key, None)
    for agent in result['agents']:
        for key in ('d', 'm', 'initial_quota', 'hard_min_quota', 'a', 'b', 'h', 'B'):
            agent.pop(key, None)
    return result


def preset(count=2):
    if type(count) is not int or not 1 <= count <= 1000:
        raise ValueError('electricity_count_must_be_1_to_1000')
    rows = []
    for index in range(count):
        buyer = index % 2 == 0
        rows.append(dict(id=chr(65 + index) if count <= 26 else f'F{index + 1:03d}',
                         name=('生产企业' if buyer else '弹性企业') + f' {index + 1}',
                         initial_energy='10.0', hard_min_energy='2.0', target_energy='16.0' if buyer else '4.0',
                         max_energy='25.0', budget_cny='100.00', value_before_target_per_kwh='5.00' if buyer else '2.00',
                         value_after_target_per_kwh='1.50' if buyer else '0.20', shortfall_penalty_per_kwh='2.00' if buyer else '0.00',
                         policy={'kind': 'rule_concession'}))
    return normalize(dict(id=f'electricity_demo_{count}', name=f'{count}家单时段电量合成演示', schema_version='2', model_version=MODEL_VERSION,
                          protocol_version='continuous_v2.1', resource=dict(id='electricity', kind='electricity_energy', unit='kWh', quantity_quantum='0.1',
                          delivery_start='2026-12-07T09:00:00+08:00', delivery_end='2026-12-07T10:00:00+08:00', timezone='Asia/Hong_Kong',
                          total_supply=str(count * 10) + '.0', public_pool='0.0'),
                          money=dict(currency='CNY', base_price_per_kwh='0.60', max_compensation_per_kwh='10.00', compensation_precision=2, budget_basis='net_bill'),
                          agents=rows, run={'retries': 0}, provenance=dict(source_kind='synthetic', source_name='人工假设功能验收数据', source_version='electricity_demo_v1',
                          economic_parameters_calibrated=False, field_sources={
                              'resource': {'status': 'assumed', 'source': '1小时演示交付窗口和假设供给'},
                              'agents.energy': {'status': 'assumed', 'source': '人工设定初始产权与需求'},
                              'agents.economics': {'status': 'assumed', 'source': '人工设定价值、损失和预算，非真实利润'},
                              'money': {'status': 'assumed', 'source': '人工设定电价与补偿上限'}})))


def import_csv(text, base):
    from nego_v2.scenario import ValidationError, credential_fields
    if not isinstance(text, str):
        raise ValueError('CSV须为UTF-8文本')
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    header = reader.fieldnames or []
    errors = []
    def error(path, value, message, code, line):
        errors.append(dict(path=path, value=value, message=message, code=code, suggestion='使用电量CSV模板', line=line))
    if credential_fields({key: None for key in header}):
        error('csv.header', '[sensitive column omitted]', 'CSV不能含凭据列', 'credential_in_config', 1)
    required = set(CSV_FIELDS) - {'policy_kind', 'policy_json'}
    if not required <= set(header):
        error('csv.header', header, '缺少列：' + ', '.join(sorted(required - set(header))), 'missing_columns', 1)
    if len(set(header)) != len(header):
        error('csv.header', header, '表头列名重复', 'duplicate_columns', 1)
    unknown = set(header) - set(CSV_FIELDS)
    if unknown:
        error('csv.header', sorted(unknown), '存在不支持的列；请明确转换后再导入', 'unknown_columns', 1)
    if errors:
        raise ValidationError(errors)
    raw = external(base)
    raw['agents'] = []
    lines = []
    for index, row in enumerate(reader):
        lines.append(reader.line_num)
        if None in row:
            error(f'agents[{index}]', row[None], '数据列多于表头', 'extra_columns', reader.line_num)
        policy = {'kind': row.get('policy_kind') or 'rule_concession'}
        if row.get('policy_json'):
            try:
                policy = json.loads(row['policy_json'])
                if not isinstance(policy, dict) or (row.get('policy_kind') and policy.get('kind') != row['policy_kind']):
                    raise ValueError('policy_json须为对象，且kind须与policy_kind一致')
            except (ValueError, TypeError) as exc:
                error(f'agents[{index}].policy', row.get('policy_json'), str(exc), 'invalid_policy', reader.line_num)
                policy = {'kind': row.get('policy_kind') or 'rule_concession'}
        raw['agents'].append({**{key: row.get(key) for key in required}, 'policy': policy})
    raw['sources'] = list(raw.get('sources', [])) + [dict(kind='csv', sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(),
                                                       row_count=len(raw['agents']), conversion='decimal_strings_exact_no_rounding')]
    try:
        result = normalize(raw)
    except ValidationError as exc:
        import re
        for issue in exc.errors:
            match = re.match(r'agents\[(\d+)\]', issue['path'])
            if match and int(match[1]) < len(lines):
                issue['line'] = lines[int(match[1])]
            errors.append(issue)
    if errors:
        raise ValidationError(errors)
    return result


def export_csv(config):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for agent in config['agents']:
        writer.writerow({**{key: agent[key] for key in CSV_FIELDS if key not in ('policy_kind', 'policy_json')},
                         'policy_kind': agent['policy']['kind'], 'policy_json': json.dumps(agent['policy'], ensure_ascii=False, sort_keys=True)})
    return stream.getvalue()
