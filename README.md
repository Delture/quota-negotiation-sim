# NegoAgent G1.2 · 单时段电能配额协商实验台

G1.2在保留旧版配额/积分语义的基础上，增加单时段kWh配额模型、版本化模型连接、连续协商、SQLite权威事件、同游标权限投影及离线回放。规则、混合和直接模型策略使用同一资源约束；接受意向经最新账本检查通过后才记为成交。

请先阅读 [G1.2使用说明](docs/G1.2-使用说明.md)、[电量合同](docs/G1.2-电量合同.md)、[连接契约](docs/G1.2-连接契约.md)、[升级恢复](docs/G1.2-升级恢复.md)及[本次交付摘要](docs/G1.2-交付摘要.md)。JSON/CSV合成模板位于[scenarios](scenarios/)。完整本地验收原始文件位于交付工作区上层`规划/执行记录/G1.2/`，未随源码发布；摘要明确区分已执行结果、适用范围与已知限制。

**当前交付有固定路径约束。** `runtime_paths.py`与Windows桌面壳仅授权工作区`D:\AAA大三上\新建文件夹\NegoAgent仿真系统`，源码仓库应位于其`source-review`子目录；其他目录会被拒绝，不能把本版本当作任意目录可直接启动的通用安装包。所有运行数据、临时文件和缓存留在该工作区，不会为了移植而自动放宽路径保护。Windows CI会在隔离runner中复现此目录。

在该工作区的`source-review`目录运行离线验证：

~~~powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:NEGO_ENABLE_LIVE_TESTS = '0'
python -X utf8 -B -S tools/run_tests.py
node tools/check_g12_frontend.js --output ../.agent_tmp/frontend-new.json
node tools/check_g12_connection_editor.js --output ../.agent_tmp/editor-new.json
node tools/check_g12_pagination.js --output ../.agent_tmp/pagination-new.json
~~~

检查报告路径应使用尚不存在的新文件。CLI入口为`python -B v2_cli.py --agents 2 --cycles 10`；Windows候选使用`python -B build_v2.py --tag <新构建名>`构建，产物为`dist/NegoAgent-v2.0-<构建名>/NegoAgent-v2.0.exe`，默认运行数据为`data/runtime-g1.2`。具体工具链和路径要求见[运行路径与构建](docs/runtime-paths.md)。规则与Mock不调用真实模型；模型连接保存公开配置不自动联网，凭据仅内存提供，真实调用需显式启用和预算。

以下为保留的 legacy_v1 历史说明。它描述旧版固定五家五轮及旧路径，**不作为本工作区新版启动指令**；不要按默认路径运行旧EXE或打开默认浏览器。旧数据通过新版实验页只读兼容入口查看。

## legacy_v1 历史说明

五家企业各自掌握需求、预算和收益参数，在五轮内向其他企业报价、还价或接受交易。Python 控制器逐笔检查双方的配额、预算和收益，成交后更新账本。实验比较固定规则与五个独立模型会话的谈判结果，并用全信息整数优化求出园区福利上界。园区福利 W 是五家企业收益之和，单位为积分。

## 运行环境

在本目录打开 PowerShell。源码使用上一层课程目录的 Python 虚拟环境和 Python 标准库。从源码调用真实模型时，程序优先使用项目内的便携运行时，也可使用全局安装的 pi CLI 1.7.0。

~~~powershell
..\.venv\Scripts\python.exe --version
pi --version
~~~

默认后端是本地 Magpie。请先启动网关，确认 `http://127.0.0.1:3425/v1` 可用。pi 读取 `pi_config/models.json`，调用模型 `workbuddy/deepseek-v4.1-flash`。规则和 mock 两种模式均可离线运行。

## 打开协商控制室

Windows x64 单文件版可从本仓库的 [Releases](https://github.com/Delture/quota-negotiation-sim/releases) 下载附件 `QuotaNegotiation.exe`，双击即可打开暗色桌面窗口。程序内置 Python、Node.js 和 pi 1.7.0，窗口使用系统的 Microsoft Edge WebView2 Runtime。首次启动会解包到 `%LOCALAPPDATA%\QuotaNegotiation\runtime\<哈希前12位>\`，之后使用同一缓存。用户历史保存在 `%LOCALAPPDATA%\QuotaNegotiation\data\negotiation.db`，更新 EXE 后继续沿用。关闭窗口会同时关闭后端和谈判进程。

拿到 `QuotaNegotiation-Portable.zip` 的同学可直接把整个压缩包解压到可写目录，双击 `QuotaNegotiation.exe`。包内自带 Python、Node.js 和 pi。浏览器会打开本机控制室，左侧“运行历史”里有五场可直接回放的记录。

从源码启动时，在 PowerShell 中运行以下命令。

~~~powershell
..\.venv\Scripts\Activate.ps1
python app.py
~~~

在左侧展开“模型连接”，选择“自定义 OpenAI 兼容”，填入服务商的 Base URL、API Key 和 Model ID。需要额外请求头时，在“自定义 Header”中填写 JSON 对象。选择“Pi 五会话”和情景，点击“运行协商”。使用“固定规则”或“离线模拟”可以离线体验。

服务默认使用 `http://127.0.0.1:8765/`。若端口已被占用，启动窗口会显示实际网址。可用 `python app.py --no-browser --port 18765` 手动指定端口并自行打开浏览器。结束时在启动窗口按 Ctrl+C。便携版把历史保存在 `data/negotiation.db`，导出的回放保存在 `data/exports/`。源码版也会沿用已有的 `output/negotiation.db`。

## 构建 Windows 便携包

在 64 位 Windows 构建机安装带 npm 的 Node.js（22.19 或更高版本）。脚本从 PATH 查找 `node.exe`，也支持标准安装目录。PyInstaller 生成启动程序后，脚本拷入 Node.js，再用 npm 安装 pi 1.7.0 及运行依赖。

~~~powershell
uv pip install --python ..\.venv\Scripts\python.exe pyinstaller
..\.venv\Scripts\python.exe build_portable.py
~~~

脚本默认读取 `output/negotiation.db` 中的五场演示。若需要从头准备预置库，可在网关开启时运行 `python run_experiment.py --demo --db output/seed.db`，选用新的文件名，然后用 `python build_portable.py --seed-db output/seed.db` 打包。

构建结果是 `dist/QuotaNegotiation-Portable/` 和同级的 `QuotaNegotiation-Portable.zip`。分发时复制整个目录或 ZIP 即可。重新构建时，旧目录中新增的谈判数据和已导出的回放会备份到 `build/` 下，具体位置会显示在终端。

## 构建单文件桌面版

[Windows 构建工作流](https://github.com/Delture/quota-negotiation-sim/actions/workflows/build-windows.yml) 在推送 `main`、推送 `v*` 标签或手动运行时启动。Windows runner 使用 Python 3.12、Node.js 22 和 `desktop/go.mod` 指定的 Go 版本。它运行单元测试、构建 EXE，并在 PATH 只含 Windows 系统目录时实测内置 pi 和控制室首页。通过后可下载工作流中的 `QuotaNegotiation-Windows-x64` 产物。标签构建还会把同一个 EXE 发布到对应 Release。

本地构建使用 MyGo v0.10.0、Go 1.27.3 和上节的 PyInstaller。在仓库根目录运行以下命令。

~~~powershell
..\.venv\Scripts\python.exe build_portable.py --for-mygo
$env:CGO_ENABLED = '0'
go -C desktop build -trimpath '-ldflags=-s -w -H=windowsgui' -o ../dist/QuotaNegotiation.exe .
.\dist\QuotaNegotiation.exe --smoke-test | Out-String
~~~

单文件构建优先使用 `output/negotiation.db` 的快照，也可通过 `--seed-db` 指定种子库。干净检出时会离线生成双时段和紧预算两场规则谈判，因此 Release 首次打开就有两场可以回放。`--smoke-test` 会输出实际端口、运行时和数据库路径、pi 版本及首页状态。可用 `--port 18765` 指定测试端口。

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
| `app.py`、`web/orca_app.html` | 本地网页服务和协商控制室 |
| `build_portable.py` | 构建内置 Node.js 和 pi 的 Windows 便携包 |
| `run_experiment.py` | 单场、演示和批量实验入口 |
| `config.py`、`market.py` | 企业参数、情景、报价校验与结算 |
| `baselines.py` | 规则策略、全信息上界、时段指标 |
| `pi_agents.py`、`pi_config/models.json` | 五个独立 pi 会话、离线策略及本地模型配置 |
| `db.py` | SQLite 运行信息、动作、成交、时段快照 |
| `export_replay.py`、`web/replay_template.html` | 从数据库生成可离线打开的回放 |
| `tests/` | 市场、策略、回放和主入口测试 |
| `output/` | 本地生成的数据库、回放和批量结果 |

命令行实验默认写入 `output/negotiation.db`，可用 `--db` 指定路径。每场谈判追加一个运行编号，每次导出的页面只包含本次完成的场次。`--export-html` 默认写入 `output/replay_demo.html`，指定其他文件名即可保留先前的回放。
