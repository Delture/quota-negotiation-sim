# NegoAgent G1.2

NegoAgent 是用于单时段合成电量配额的本地协商工作台，同时保留旧版配额与积分场景及历史记录。

## 从源码运行

在仓库根目录执行命令。当前工作流使用 Python 3.12 和 Node.js 22。运行一个离线示例场次：

```powershell
python -B v2_cli.py --agents 2 --cycles 10
```

运行数据默认写入 `data/runtime-g1.2/`。要选择其他工作区，可将 `NEGO_WORKSPACE` 设为已有目录，或在 CLI/桌面程序中传入 `--workspace`。应用创建的文件都必须位于所选工作区内。

场景样例位于 `scenarios/`。导入 JSON 或 CSV 前，请阅读 [G1.2 使用说明](docs/G1.2-使用说明.md)。模型边界、单位和账务规则见[电量合同](docs/G1.2-电量合同.md)。

## 构建 Windows 桌面程序

准备 Python、PyInstaller 和 `desktop/go.mod` 声明的 Go 版本，然后运行：

```powershell
python -B build_v2.py --tag local
```

构建输入与产物写入仓库的 `build/` 和 `dist/`。工作区选择和存储边界见[运行路径与构建](docs/runtime-paths.md)。

## 检查源码

```powershell
python -X utf8 -B -S tools/run_tests.py
$reports = Join-Path .agent_tmp ([guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $reports -Force | Out-Null
node tools/check_g12_frontend.js --output (Join-Path $reports 'frontend.json')
node tools/check_g12_connection_editor.js --output (Join-Path $reports 'connection-editor.json')
node tools/check_g12_pagination.js --output (Join-Path $reports 'pagination.json')
```

Python 测试可能跳过依赖可选旧版程序或模型运行时的项目；跳过项会与通过项分开报告。前端检查使用 Node 内置 VM，不等同于桌面交互验收。

## 旧版兼容

已有 `piecewise_v2` 场次保留原配额、积分和历史语义。G1.2 电量场次使用 kWh 和 CNY，并要求支持 G1.2 的数据库结构。用新版本打开数据库前先备份，参见[升级与恢复](docs/G1.2-升级恢复.md)。
