"""为 Windows x64 装配便携目录或 MyGo 的内嵌运行时。"""

import argparse
import filecmp
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from legacy.pi_agents import PI_PACKAGE
from legacy.run_experiment import make_plan, period_names


ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
NAME = "QuotaNegotiation-Portable"
PI_VERSION = "1.7.0"
ASSETS = ("web/orca_app.html", "web/replay_template.html", "pi_config/models.json")
GUIDE = """园区配额谈判 · Windows 便携版
1. 将整个 ZIP 解压到可写目录，例如桌面。
2. 双击 QuotaNegotiation.exe，浏览器会自动打开协商控制室。
3. 若浏览器没有打开，将启动窗口中的本机网址复制到浏览器。
4. 展开左侧“模型连接”，选择“自定义 OpenAI 兼容”。
5. 填入服务商的 Base URL、API Key 和 Model ID。服务商要求的额外请求头可填在下方。
6. 选择“Pi 五会话”和情景，点击“运行协商”。运行时请保持模型接口可访问。
7. 左侧“运行历史”预置了五场谈判。选中场次、时段和轮次即可回放，也可点击“导出回放”。
8. 使用“固定规则”或“离线模拟”可以离线运行。新场次保存在 data/negotiation.db。
9. 结束时，在启动窗口按 Ctrl+C 或关闭窗口即可停止服务。
"""


def copy_seed(source, destination, *, require_demo=True):
    if not source.is_file():
        raise FileNotFoundError(f"找不到演示数据库 {source}。请先运行 run_experiment.py --demo。")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if require_demo:
            expected = [(name, mode, hidden, len(period_names(name))) for name, mode, hidden, _ in
                        make_plan(argparse.Namespace(demo=True, offline=False))]
            rows = db.execute("""
                SELECT json_extract(metadata, '$.scenario'), json_extract(metadata, '$.mode'),
                       json_extract(metadata, '$.hide_reason'),
                       (SELECT COUNT(*) FROM period_snapshots WHERE run_id = runs.id)
                FROM runs ORDER BY id
            """).fetchall()
            if rows != expected:
                raise ValueError("预置库需要 --demo 生成的五场完整记录。可用 --seed-db 指定单独的演示库。")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not require_demo or db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            with closing(sqlite3.connect(destination)) as snapshot:
                db.backup(snapshot)
        else:
            shutil.copyfile(source, destination)


def install_runtime(package, node):
    runtime = package / "runtime"
    (runtime / "node").mkdir(parents=True)
    bundled_node = runtime / "node/node.exe"
    shutil.copy2(node, bundled_node)
    pi_dir = runtime / "pi"
    pi_dir.mkdir()
    npm_cli = node.parent / "node_modules/npm/bin/npm-cli.js"
    subprocess.run([node, npm_cli, "install", "--prefix", pi_dir, "--omit=dev", "--prefer-offline",
                    "--no-audit", "--no-fund", "--no-save", "--package-lock=false",
                    f"@earendil-works/pi-coding-agent@{PI_VERSION}"], check=True, cwd=pi_dir)
    cli = pi_dir / PI_PACKAGE / "dist/bundle/cli.js"
    system = Path(os.environ["SystemRoot"])
    env = {**os.environ, "PATH": os.pathsep.join(map(str, (system / "System32", system)))}
    env.pop("NODE_PATH", None)
    version = subprocess.check_output([bundled_node, cli, "--version"], cwd=package, env=env,
                                      text=True, encoding="utf-8", timeout=30).strip()
    if version != PI_VERSION:
        raise RuntimeError(f"内置 pi 版本为 {version!r}，需要 {PI_VERSION}。")


def archive_package(package, archive):
    with tempfile.TemporaryDirectory(dir=archive.parent) as temp:
        path = shutil.make_archive(str(Path(temp) / NAME), "zip", root_dir=package.parent,
                                   base_dir=package.name)
        Path(path).replace(archive)


def build(seed=None, *, for_mygo=False):
    if sys.platform != "win32":
        raise SystemExit("请在 Windows 上运行此构建脚本。")
    node = Path(shutil.which("node.exe") or Path(os.environ["ProgramFiles"]) / "nodejs/node.exe")
    if not node.is_file():
        raise FileNotFoundError("构建机缺少 node.exe，请安装带 npm 的 Node.js。")
    BUILD.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    target = DIST / NAME
    archive = DIST / (NAME + ".zip")
    with tempfile.TemporaryDirectory(prefix="portable-", dir=BUILD) as temp:
        work = Path(temp)
        package = work / NAME
        source = seed if seed is not None else ROOT / "output/negotiation.db"
        destination = package / ("seed/negotiation.db" if for_mygo else "data/negotiation.db")
        if for_mygo and seed is None and not source.exists():
            for scenario in ("two_period", "tight_budget_100"):
                subprocess.run([sys.executable, ROOT / "legacy/run_experiment.py", "--mode", "rule",
                                "--scenario", scenario, "--db", destination,
                                "--export-html", work / "replay.html"], check=True, cwd=ROOT)
        else:
            copy_seed(source, destination, require_demo=not for_mygo)
        exe_name = "QuotaBackend" if for_mygo else "QuotaNegotiation"
        subprocess.run([sys.executable, "-m", "PyInstaller", "--onedir", "--console", "--noupx",
                        "--noconfirm", "--log-level", "WARN", "--name", exe_name,
                        "--distpath", work, "--workpath", work / "pyinstaller", "--specpath", work,
                        ROOT / "legacy/app.py"], check=True, cwd=ROOT)
        for entry in (work / exe_name).iterdir():
            entry.rename(package / entry.name)
        for relative in ASSETS:
            dest = package / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, dest)
        install_runtime(package, node)
        if for_mygo:
            desktop = ROOT / "desktop"
            payload = Path(shutil.make_archive(str(work / "runtime"), "zip", root_dir=package))
            with payload.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            checksum = work / "runtime.sha256"
            checksum.write_text(digest + "\n", encoding="ascii")
            payload.replace(desktop / "runtime.zip")
            checksum.replace(desktop / checksum.name)
            print(f"MyGo 运行时 {desktop / 'runtime.zip'} ({digest})")
            return
        (package / "使用说明.txt").write_text(GUIDE, encoding="utf-8-sig")
        staged_zip = work / archive.name
        archive_package(package, staged_zip)

        # 只替换本项目的构建产物。旧版本中新增的场次和回放保存到 build。
        if target.exists():
            if target.resolve() != DIST.resolve() / NAME or not (target / "QuotaNegotiation.exe").is_file():
                raise ValueError(f"输出位置已有其他目录，请检查 {target}")
            previous_data = target / "data"
            old_db = previous_data / "negotiation.db"
            if previous_data.is_dir() and (set(previous_data.iterdir()) != {old_db} or
                                           not filecmp.cmp(old_db, package / "data/negotiation.db", shallow=False)):
                backup = Path(tempfile.mkdtemp(prefix="saved-", dir=BUILD)) / "data"
                shutil.copytree(previous_data, backup)
                print(f"旧版谈判数据已备份到 {backup}", flush=True)
            target.rename(work / "previous")
        try:
            package.rename(target)
            staged_zip.replace(archive)
        except OSError:
            if not package.exists() and target.exists():
                target.rename(package)
            if (work / "previous").exists():
                (work / "previous").rename(target)
            raise
    print(f"便携目录 {target}\n压缩包 {archive}（{archive.stat().st_size:,} 字节）")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-db", type=Path, help="指定预置库，默认读取 output/negotiation.db")
    parser.add_argument("--for-mygo", action="store_true", help="生成 desktop/runtime.zip 和 SHA-256")
    args = parser.parse_args()
    build(args.seed_db, for_mygo=args.for_mygo)
