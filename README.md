# 产业园用能配额谈判

五家企业各自掌握需求、预算和收益参数，在五轮内向其他企业报价、还价或接受交易。Python 控制器逐笔检查双方的配额、预算和收益，成交后更新账本。实验比较固定规则与五个独立模型会话的谈判结果，并用全信息整数优化求出园区福利上界。园区福利 W 是五家企业收益之和，单位为积分。

## 运行环境

在本目录打开 PowerShell。程序使用上一层课程目录的 Python 虚拟环境和 Python 标准库。真实模型组还需要全局安装的 pi CLI，本项目使用 1.7.0。

~~~powershell
..\.venv\Scripts\python.exe --version
pi --version
~~~

默认后端是本地 Magpie。请先启动网关，确认 `http://127.0.0.1:3425/v1` 可用。pi 读取 `pi_config/models.json`，调用模型 `workbuddy/deepseek-v4.1-flash`。规则和 mock 两种模式均可离线运行。

## 运行实验

**运行全部测试**。本地可用时，测试也会启动五个 pi 会话，完成两轮真实调用。

~~~powershell
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

**生成演示并打开回放**。演示使用轮转编号 0。规则组和模型组先各跑一场双时段谈判，供给从 100 降到 85。接着在常规供给下跑一场模型无理由消融，再在紧预算下各跑一场规则和模型。回放页可选场次、时段和轮次，点击成交记录可查看双方的账单与收益变化。

~~~powershell
..\.venv\Scripts\python.exe run_experiment.py --demo
Start-Process .\output\replay_demo.html
~~~

**离线演示**。用 mock 代替演示中的模型组，回放表头会标明“离线模拟”。

~~~powershell
..\.venv\Scripts\python.exe run_experiment.py --demo --offline --export-html output/replay_offline.html
~~~

**运行单场**。默认使用 `--mode rule --scenario two_period --run-index 0`。轮转编号可选 0 到 4。同一编号在同一轮采用相同的裁决顺序。`--hide-reason` 隐藏企业给对方的自然语言理由，保留报价条款和控制器的裁决记录。

~~~powershell
..\.venv\Scripts\python.exe run_experiment.py --mode rule --scenario cut_85 --run-index 2 --export-html output/rule_85.html
..\.venv\Scripts\python.exe run_experiment.py --mode pi --scenario normal_100 --hide-reason --export-html output/no_reason.html
~~~

| 情景 | 供给与初始条件 |
| --- | --- |
| `normal_100` | 总供给 100，每家初始配额 20 |
| `cut_85` | 总供给 85，每家初始配额 17 |
| `tight_budget_100` | 总供给 100，冷链企业 B 的预算由 96 降至 48 |
| `two_period` | 先跑常规供给，再降至 85。第二时段重置账本、待处理报价和私有会话，保留公开成交历史 |

**切换至 DeepSeek 官方后端**。首次配置时从样例创建 `.env`，把其中的 `DEEPSEEK_API_KEY` 改为自己的密钥并保存。已设置的同名环境变量优先。选择 `--backend deepseek` 后，pi 使用官方 `deepseek-flash`。

~~~powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
..\.venv\Scripts\python.exe run_experiment.py --mode pi --backend deepseek --scenario normal_100 --export-html output/deepseek.html
~~~

**批量比较**。三个单时段情景各跑 N 场规则、N 场带理由模型和 N 场无理由模型。默认 N=5，共 45 场谈判。三组按场次配对使用轮转编号，超过五场后循环。批量中的 `cut_85` 从空历史开始。每个情景的全信息上界只求解一次。

~~~powershell
..\.venv\Scripts\python.exe run_experiment.py --batch --runs-per-scenario 5 --export-html output/replay_batch.html
~~~

可在同一命令后加 `--offline` 验证批量流程。终端打印汇总，回放表显示各组期末福利的中位数。回放旁的 `batch_summary.json` 保存逐场指标、各企业收益、最优分配和汇总，`batch_summary.csv` 列出各组的场数、成交率以及各指标的中位数和范围。未成交场次计入成交率的分母，首次成交轮次仅统计有成交的场次。

耗时从时段准备计到末轮裁决入库，包含五家企业并发等待的实际时间。上界单独记录求解时间，成交笔数和协议率留空。总 token 采用 pi 返回的用量，包括输入、输出和缓存读写。

## 目录

| 路径 | 用途 |
| --- | --- |
| `run_experiment.py` | 单场、演示和批量实验入口 |
| `config.py`、`market.py` | 企业参数、情景、报价校验与结算 |
| `baselines.py` | 规则策略、全信息上界、时段指标 |
| `pi_agents.py`、`pi_config/models.json` | 五个独立 pi 会话、离线策略及本地模型配置 |
| `db.py` | SQLite 运行信息、动作、成交、时段快照 |
| `export_replay.py`、`web/replay_template.html` | 从数据库生成可离线打开的回放 |
| `tests/` | 市场、策略、回放和主入口测试 |
| `output/` | 本地生成的数据库、回放和批量结果 |

默认数据库为 `output/negotiation.db`，可用 `--db` 指定路径。每场谈判追加一个运行编号，每次导出的页面只包含本次完成的场次。`--export-html` 默认写入 `output/replay_demo.html`，指定其他文件名即可保留先前的回放。
