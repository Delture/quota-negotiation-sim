"""从 SQLite 导出可直接离线打开的园区配额谈判回放。"""

import argparse
import json
from pathlib import Path

from legacy import db
from legacy.baselines import solve_full_info_optimum
from legacy.config import BASE_FEE, MAX_ROUNDS, SCENARIOS
from legacy.market import MarketEnv


TEMPLATE = Path(__file__).resolve().parent.parent / "web" / "replay_template.html"
PLACEHOLDER = "__REPLAY_DATA_JSON__"


def _welfare_bound(snapshot, computed):
    metrics = snapshot["metrics"]
    for key in ("optimal_welfare", "w_star", "upper_bound"):
        if isinstance(metrics.get(key), (int, float)):
            return metrics[key]

    # 老快照可能没保存指标。按本时段实际供给、需求和预算匹配同一个基准求解器。
    for name, settings in SCENARIOS.items():
        if (settings["total_supply"], settings["initial_quota"]) != (snapshot["total_supply"], snapshot["initial_quota"]):
            continue
        expected = MarketEnv(name).enterprises
        actual = snapshot["enterprises"]
        fields = ("d", "m", "a", "b", "h", "B")
        if expected.keys() == actual.keys() and all(
            actual[i][key] == ent[key] for i, ent in expected.items() for key in fields
        ):
            if name not in computed:
                computed[name] = solve_full_info_optimum(name)["optimal_welfare"]
            return computed[name]
    return None


def export_replay_html(db_path, run_ids, output_html_path, comparison=None):
    """导出一个或多个运行，返回 HTML 的 Path。run_ids 可为整数或编号序列。

    comparison 可传按场景排列的字典列表。scenario 是场景编号，rule、llm、
    upper_bound、ablation 各列为期末福利数值，缺测可留空。也接受每行包含
    scenario、method、final_welfare 的逐方法记录。
    """
    if isinstance(run_ids, (int, str)):
        run_ids = [run_ids]
    runs, computed_bounds = [], {}
    for run_id in run_ids:
        replay = db.load_run_for_replay(db_path, run_id)
        replay["welfare_bounds"] = {
            row["period_idx"]: _welfare_bound(row, computed_bounds) for row in replay["period_snapshots"]
        }
        runs.append(replay)
    if not runs:
        raise ValueError("请至少选择一条运行记录")

    payload = {"runs": runs, "base_fee": BASE_FEE, "max_rounds": MAX_ROUNDS}
    if comparison is not None:
        if not isinstance(comparison, list):
            raise ValueError("comparison 应为 JSON 列表")
        payload["comparison"] = comparison

    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise ValueError("回放模板须包含一个数据占位符")
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # 任意大小写的结束标签都不能提前结束脚本，JSON 解码后仍能取回原文。
    data = (data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    output = Path(output_html_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(template.replace(PLACEHOLDER, data), encoding="utf-8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="实测 SQLite 数据库")
    parser.add_argument("--run-ids", required=True, nargs="+", type=int, help="一个或多个运行编号")
    parser.add_argument("--output", "--out", required=True, type=Path, help="输出 HTML 路径")
    parser.add_argument("--comparison", type=Path, help="可选的实验对比 JSON 列表文件")
    args = parser.parse_args()
    comparison = None
    if args.comparison:
        comparison = json.loads(args.comparison.read_text(encoding="utf-8-sig"))
    print(export_replay_html(args.db, args.run_ids, args.output, comparison))


if __name__ == "__main__":
    main()
