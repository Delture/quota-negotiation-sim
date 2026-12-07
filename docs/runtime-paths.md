# 工作区、运行时与构建

应用将数据库、导出文件、临时文件、缓存、浏览器配置和构建产物保存在选定的工作区内。路径检查会解析已有链接，并拒绝指向工作区之外的目标。

## Select a workspace

工作区选择优先级如下：

1. 应用入口提供时，优先使用显式 `--workspace` 参数。
2. 其次使用环境变量 `NEGO_WORKSPACE`。
3. 默认值：源码运行使用仓库根目录；打包后的桌面程序使用 EXE 所在目录。

所选目录必须已存在且可写。如果仓库或 EXE 目录只读，请另选工作区。`NEGO_RUNTIME_ROOT` 或 `--runtime-root` 可指定运行数据子目录，但该目录必须留在工作区内。

Python CLI 和 Go 桌面程序均接受 `--workspace` 与 `--runtime-root`。没有工作区参数的维护工具可使用 `NEGO_WORKSPACE`。相对路径按工作区解析；符号链接或 junction 指向工作区外时会被拒绝。

## Run and build

从仓库根目录运行离线 CLI 时，数据库默认写入 `data/runtime-g1.2/`：

```powershell
python -B v2_cli.py --agents 2 --cycles 10
```

Windows 桌面程序需要 Python、PyInstaller 和 `desktop/go.mod` 声明的 Go 版本：

```powershell
python -B build_v2.py --tag local
```

构建输入快照和产物位于所选工作区的 `build/` 与 `dist/`，默认即仓库内目录。构建不要求特定父目录或盘符，也不会自动下载 Go 工具链；它使用 PATH 中已安装的 Go，并下载、校验 `go.mod` / `go.sum` 锁定的模块。桌面界面要求系统已安装 WebView2 Runtime。

## Storage map

| 数据 | 默认位置 |
| --- | --- |
| SQLite runtime data and WebView profile | `<workspace>/data/runtime-g1.2/` |
| Application temporary files | `<workspace>/.agent_tmp/` |
| Application caches | `<workspace>/.agent_cache/` |
| Build intermediates | `<workspace>/build/` |
| Desktop output | `<workspace>/dist/` |

导出文件和恢复后的数据库必须使用工作区内的新路径。恢复期间源数据库只读，且不得覆盖已有目标。仓库忽略本地运行数据、缓存、构建输出和生成的 EXE。
