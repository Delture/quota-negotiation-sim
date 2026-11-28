"""园区企业、场景和统一结算公式。企业编号为 A 至 E。"""

BASE_FEE = 2
MAX_COMP_PER_UNIT = 20
MAX_ROUNDS = 5

ENTERPRISES = {
    "A": dict(name="精密加工", d=34, m=24, a=12, b=5, h=5, B=110, style="避免停线，优先补齐缺口"),
    "B": dict(name="冷链仓储", d=30, m=23, a=10, b=3, h=6, B=96, style="保守，控制补偿支出"),
    "C": dict(name="电子装配", d=32, m=19, a=9, b=6, h=2, B=90, style="均衡，争取额外产量"),
    "D": dict(name="包装印刷", d=26, m=14, a=7, b=3, h=1, B=80, style="可移峰，按报价出售余量"),
    "E": dict(name="物流充电", d=24, m=10, a=6, b=2, h=0, B=72, style="灵活调度，优先交换"),
}

SCENARIOS = {
    "normal_100": dict(total_supply=100, initial_quota=20, budget_overrides={}),
    "cut_85": dict(total_supply=85, initial_quota=17, budget_overrides={}),
    "tight_budget_100": dict(total_supply=100, initial_quota=20, budget_overrides={"B": 48}),
}


def calc_bill(x, net_transfer):
    """净补偿支出为正表示付给对方，为负表示收到补偿。"""
    return BASE_FEE * x + net_transfer


def calc_utility(ent, x, net_transfer):
    m = ent["m"]
    value = ent["a"] * min(x, m) + ent["b"] * max(0, x - m)
    shortage_loss = ent["h"] * max(0, m - x)
    return value - shortage_loss - calc_bill(x, net_transfer)
