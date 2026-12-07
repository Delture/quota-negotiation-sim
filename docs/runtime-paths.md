# NegoAgent v2.0 工作区运行与构建

此 G1.2 交付只授权在 `D:\AAA大三上\新建文件夹\NegoAgent仿真系统` 内产生应用可控写入。工作区外只读，旧 `QuotaNegotiation.exe` 不由本构建修改或启动。程序没有自动安装、自动更新或注册系统服务行为。

## 正常桌面入口

构建产物使用新名称 `source-review/dist/NegoAgent-v2.0-<构建标识>/NegoAgent-v2.0.exe`。双击后使用已安装的 WebView2、工作区内独立配置和本机后端。默认运行根目录是 `<工作区>/data/runtime-g1.2`。

参数：`--workspace <授权工作区>`、`--runtime-root <工作区内目录>`、`--port 0`。授权工作区以源码中的固定路径校验；路径解析检查已有父目录的符号链接和 junction，拒绝跳出工作区。迁移到其他位置必须先取得新的用户授权并重新配置，不能靠传入任意工作区绕过约束。

可选诊断入口 `NegoAgent-v2.0-check.exe --smoke-test` 启动后端、核对本机授权接口和首页并退出，输出不含访问令牌的 JSON。它不是三图交互验收的替代。

实际桌面 UI 验收可显式指定 `--inspect-port 9223`，仅此时启用 `127.0.0.1` 上的 WebView CDP 检查端口。默认值0关闭，未保存为设置、未注册服务。检查端口具有页面控制能力，验收结束关闭该窗口即可关闭端口；普通使用不应添加此参数。

`tools/ui_desktop_probe.py --exe <新版GUI EXE> --runtime-root <工作区内测试目录> --evidence-dir <工作区内证据目录> --inspect-port 9223` 启动自己的桌面实例，先核对 WebView 子进程的 `--user-data-dir` 和监听地址，再使用已安装 Playwright 的 `connect_over_cdp` 连接已有 WebView。脚本不启动默认浏览器、不下载浏览器，截图和原始检查记录在证据目录，最后向自己的窗口发送关闭消息并检查后代退出。CDP 不可用时保存明确失败记录，不能以网页浏览器截图冒作桌面验收。

本机 WebView2 158.0.4370.45 的实际检查中，页面正常渲染，但显式端口与自动端口均未开放 CDP。失败、监听状态和真实窗口截图保存在验收记录中。为继续测试，`--with-acceptance` 可另外生成 `NegoAgent-v2.0-acceptance.exe`：它使用相同冻结后端、页面和桌面主代码，仅由 Go `acceptance` 编译标签额外加入原生 `Page.EvalContext` / `Window.CapturePage` 验收接口。接口需要显式 `--ui-test-output <工作区内证据目录>`，绑定随机 loopback 端口并使用临时 Bearer token，拒绝跨来源请求，退出移除握手文件。普通 EXE 和 console smoke EXE 不含该接口。

验收接口提供 `/status`、`/eval`、`/capture`、`/resize`、`/close`，用于通过实际 DOM 正常按钮处理程序测试用户流程、截图、窄窗与回收。自动化方法和普通用户手工操作应分别报告，外部新手实测不能由自动化替代。

离线回放使用 `NegoAgent-v2.0.exe --replay "<工作区内导出的 HTML>"`，仍在本程序隔离 WebView 中打开，不启动系统默认浏览器。HTML 路径需位于工作区、存在且扩展名为 `.html`；查看入口不启动协商。所有 `window.open` 新窗口请求均被桌面壳拒绝，防止默认浏览器绕过配置路径。

## 写入清单

| 内容 | 位置 |
|---|---|
| SQLite、WAL、SHM、导出、日志 | `data/runtime-g1.2` 中后端管理的子目录 |
| 运行时 ZIP 解包 | `data/runtime-g1.2/runtime/<内容哈希>` |
| WebView 用户数据、缓存、崩溃目录 | `data/runtime-g1.2/webview` |
| 进程 USERPROFILE、APPDATA、LOCALAPPDATA | `data/runtime-g1.2/profile` |
| 启动端口与临时令牌 | `.agent_tmp/nego-v2-listen-*`，退出移除 |
| 通用进程临时文件 | `.agent_tmp` |
| 下载的 Go ZIP、解压工具链、来源摘要 | `.agent_cache/tools` |
| Go 模块、编译缓存 | `.agent_cache/go-mod`、`.agent_cache/go-build` |
| Go 临时文件 | `.agent_tmp/go` |
| PyInstaller、pip、npm 可控缓存 | `.agent_cache` 对应子目录 |
| 构建过程、日志、嵌入运行时 | `source-review/build/v2-<构建标识>` |
| 新版桌面产物与哈希清单 | `source-review/dist/NegoAgent-v2.0-<构建标识>` |

所有环境设置仅影响当前进程与子进程，未修改注册表或系统环境变量。未改写 HOME、CODEX_HOME。WebView 禁用首启导入、后台更新与崩溃上报，并明确缓存/崩溃目录；使用已有运行时，不执行安装器。系统自身日志不作为应用数据路径，实际桌面验收仍应记录子进程命令行和配置路径。

## 构建

优先复用已经核验的工作区工具链，本轮无需全局安装。使用已有 Python/PyInstaller；Go 固定 `1.27.3`，从 `go.dev` 官方元数据获取 SHA-256，下载 ZIP 到工作区并校验后解压，不运行安装器。

```powershell
.\tools\build-v2.ps1 -PrepareToolchain
.\tools\build-v2.ps1 -Tag g1.2-rc1 -WithAcceptance
```

构建标识不得复用已存在目录，避免覆盖旧构建、运行数据或唯一备份。构建先在 `build/v2-<标识>/source` 冻结后端、网页、场景和桌面源码，编译器只读取该快照。构建目录内保存后端和桌面编译日志；交付目录包含构建清单、实际编译源码文件哈希、工具版本和产物 SHA-256。编译成功不自动宣称运行验收成功。

交付目录同时包含 `source/` 精确源码快照（含 tests、tools、docs、scenarios），并在顶层提供 docs、scenarios。`build-manifest.json` 的 `source_manifest_sha256`、`source_files`、`delivery_files` 和 `runtime_archive` 分别绑定源码、交付文件及实际嵌入的运行时 ZIP。复算、时序重建、恢复和校验工具从 `source/tools/` 使用。

Go 模块版本固定在 `desktop/go.mod/go.sum`。准备阶段先使用官方模块代理，连接失败时尝试 `goproxy.cn` 镜像；每个模块仍与仓库既有 `go.sum` 校验，模块锁发生变化则停止。准备完成后执行 `go mod verify`，构建阶段关闭模块网络访问。首次下载的来源记录和摘要位于 `.agent_cache/tools`。

## 升级与恢复

G1.2默认数据根与旧G1.1的 `data/runtime-g1.1` 分开。含新电量模型的数据库不能交给rc2；首次电量场景的版本保护、升级前备份与配对回退详见 `G1.2-升级恢复.md`。仅旧模型历史继续保留原单位和模型版本。

关闭旧窗口并确认后端已退出，先通过后端一致性备份入口保存当前库，保留应用版本与备份对应关系，再使用新文件名启动新版本。不同嵌入运行时按内容哈希并存；解包中断不会替换已验证运行时。损坏缓存先移入同一 runtime 目录下 `.corrupt-*` 保留诊断，数据库不受该操作影响。

首次 v2 不覆盖或打开旧 EXE 使用的唯一库；旧库迁移和恢复由后端的只读导入、一致性备份及版本校验流程执行。恢复前停止权威写入者并保留失败库副本。旧版本不得直接打开 v2 数据库。

退出时桌面先撤销端口租约，请求后端收尾，最多等待5秒，再关闭 Windows Job Object 终止该后端及其后代；随后移除本次端口与令牌临时目录。API 凭据由后端/前端会话内存管理，启动令牌不会写入构建清单或 smoke 输出。

## 本轮工具路径事故披露

2026-12-06独立复算准备时，不确定的 `import tests...` 命中安装目录第三方包，间接创建工作区外 `D:\tmp\Ultralytics\settings.json`（572字节）。已立即报告并停止该导入，外部文件没有自行清理；详见项目内 `规划/执行记录/G1.2/20261206-upgrade/energy/FILESYSTEM-INCIDENT.md`。不能把本文件的应用受控路径合同表述为整个执行过程已零外部写入。后续标准库核验使用 `python -I -B -S` 与确切文件加载；工作区外清理仍须独立授权。
