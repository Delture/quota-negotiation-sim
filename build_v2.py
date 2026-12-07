"""Build the G1 desktop without installing tools or writing outside its workspace."""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
from nego_v2.runtime_paths import RuntimePaths

APP_VERSION = '2.0.0-g1.2'
ASSETS = ('web/v2.html', 'web/v2.js', 'web/v2.css', 'web/replay_template.html')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def json_write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def environment(paths):
    paths.activate()
    env = os.environ.copy()
    env.update(GOENV='off', GOTELEMETRY='off', GOTOOLCHAIN='local',
               CGO_ENABLED='0', GOWORK='off', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE='1')
    env['GOTMPDIR'] = str(paths.directory(paths.workspace / '.agent_tmp/go'))
    env['PYINSTALLER_CONFIG_DIR'] = str(paths.directory(paths.workspace / '.agent_cache/pyinstaller'))
    env['PIP_CACHE_DIR'] = str(paths.directory(paths.workspace / '.agent_cache/pip'))
    env['npm_config_cache'] = str(paths.directory(paths.workspace / '.agent_cache/npm'))
    # Never consult or alter a user's npm configuration while preparing artifacts.
    env['npm_config_userconfig'] = str(paths.checked(paths.workspace / '.agent_cache/npm-user.conf'))
    return env


def prepare_go(env):
    executable = shutil.which('go', path=env.get('PATH'))
    if executable is None:
        raise RuntimeError('Go is required on PATH; install the version in desktop/go.mod or use actions/setup-go')
    version = subprocess.check_output([str(executable), 'version'], env=env, cwd=ROOT, text=True).strip()
    actual_match = re.search(r'\bgo(\d+\.\d+(?:\.\d+)?)\b', version)
    required_match = re.search(r'(?m)^go\s+(\d+\.\d+(?:\.\d+)?)\s*$', (ROOT / 'desktop/go.mod').read_text(encoding='utf-8'))
    if not actual_match or not required_match:
        raise RuntimeError(f'Unexpected Go version output: {version}')
    actual = tuple(map(int, actual_match.group(1).split('.')))
    required = tuple(map(int, required_match.group(1).split('.')))
    if actual < required:
        raise RuntimeError(f'Go {required_match.group(1)} or newer is required by desktop/go.mod; found {version}')
    return Path(executable)


def archive_runtime(package, output):
    manifest = {'version': APP_VERSION, 'files': {path.relative_to(package).as_posix(): digest(path)
                for path in sorted(package.rglob('*')) if path.is_file() and path.name != 'runtime-manifest.json'}}
    json_write(package / 'runtime-manifest.json', manifest)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(package.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(package).as_posix())


def prepare_modules(go, paths, env):
    """Fetch only versions already locked in go.sum; retain integrity checks."""
    module_root = paths.directory(paths.workspace / '.agent_cache/go-modules')
    before = {name: (ROOT / 'desktop' / name).read_bytes() for name in ('go.mod', 'go.sum')}
    for name, contents in before.items():
        paths.checked(module_root / name).write_bytes(contents)
    log_path = paths.checked(module_root / 'download.log')
    with log_path.open('w', encoding='utf-8') as log:
        for proxy in ('https://proxy.golang.org', 'https://goproxy.cn'):
            fetch_env = dict(env, GOPROXY=proxy, GOSUMDB='off')
            log.write('Pinned modules via ' + proxy + '\n')
            log.flush()
            result = subprocess.run([str(go), 'mod', 'download', '-json', 'all'], cwd=module_root, env=fetch_env,
                                    stdout=log, stderr=subprocess.STDOUT)
            if any((module_root / name).read_bytes() != contents for name, contents in before.items()):
                raise RuntimeError('Dependency lock changed unexpectedly; inspect before building')
            if result.returncode == 0:
                subprocess.run([str(go), 'mod', 'verify'], cwd=module_root, env=dict(fetch_env, GOPROXY='off'),
                               stdout=log, stderr=subprocess.STDOUT, check=True)
                return
    raise RuntimeError('Pinned module preparation failed; see ' + str(log_path))


def snapshot_source(destination):
    """Freeze the exact inputs consumed by PyInstaller and Go before compilation."""
    destination.mkdir()
    for path in sorted(ROOT.glob('*.py')):
        shutil.copy2(path, destination / path.name)
    for folder in ('nego_v2', 'legacy', 'web', 'scenarios', 'pi_config', 'desktop', 'docs', 'tools', 'tests'):
        source = ROOT / folder
        if not source.is_dir():
            continue
        for path in sorted(source.rglob('*')):
            if not path.is_file() or path.suffix not in {'.go', '.mod', '.sum', '.js', '.css', '.html', '.json', '.py', '.ps1', '.md', '.csv'}:
                continue
            target = destination / path.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    hashes = {path.relative_to(destination).as_posix(): digest(path) for path in sorted(destination.rglob('*')) if path.is_file()}
    json_write(destination / 'source-manifest.json', {'files': hashes})
    return hashes


def build(paths, env, *, backend_only=False, tag=None, acceptance=False):
    if sys.platform != 'win32':
        raise RuntimeError('Windows x64 desktop build required')
    missing = [name for name in ('v2_app.py', *ASSETS) if not (ROOT / name).is_file()]
    if missing:
        raise FileNotFoundError('Source files not ready: ' + ', '.join(missing))
    build_tag = tag or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    if not build_tag or '..' in build_tag or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_. ' for c in build_tag) or ' ' in build_tag:
        raise ValueError('Build tag must contain only letters, digits, single dots, dash and underscore')
    work = paths.checked(paths.workspace / 'build' / ('v2-' + build_tag))
    destination = paths.checked(paths.workspace / 'dist' / ('NegoAgent-v2.0-' + build_tag))
    if work.exists() or destination.exists():
        raise FileExistsError('Use a new build tag; existing artifacts and data are preserved')
    work.mkdir(parents=True)
    snapshot = work / 'source'
    source_hashes = snapshot_source(snapshot)
    command = [sys.executable, '-B', '-m', 'PyInstaller', '--onedir', '--console', '--noupx', '--noconfirm',
               '--clean', '--name', 'NegoBackend-v2', '--distpath', str(work / 'backend'),
               '--workpath', str(work / 'pyinstaller'), '--specpath', str(work),
               '--log-level', 'WARN', str(snapshot / 'v2_app.py')]
    with (work / 'backend-build.log').open('w', encoding='utf-8') as log:
        subprocess.run(command, cwd=snapshot, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    package = work / 'backend/NegoBackend-v2'
    # Candidate reconstruction verifies the precise code used by this backend.
    audit_source = package / 'audit_source'
    audit_source.mkdir()
    for name in ('concession.py','policies.py','scenario.py','evaluation.py','electricity.py'):
        shutil.copy2(snapshot / 'nego_v2' / name, audit_source / name)
    for relative in ASSETS:
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snapshot / relative, target)
    if (snapshot / 'scenarios').is_dir():
        shutil.copytree(snapshot / 'scenarios', package / 'scenarios')
    if backend_only:
        print(json.dumps({'backend': str(package), 'build_log': str(work / 'backend-build.log')}, ensure_ascii=False))
        return
    go = prepare_go(env)
    prepare_modules(go, paths, env)
    env = dict(env, GOPROXY='off', GOSUMDB='off')
    shell = work / 'shell'
    shell.mkdir()
    for path in (snapshot / 'desktop').iterdir():
        if path.suffix == '.go' or path.name in ('go.mod', 'go.sum'):
            shutil.copy2(path, shell / path.name)
    payload = shell / 'runtime.zip'
    archive_runtime(package, payload)
    (shell / 'runtime.sha256').write_text(digest(payload) + '\n', encoding='ascii')
    destination.mkdir(parents=True)
    exe = destination / 'NegoAgent-v2.0.exe'
    go_cmd = [str(go), 'build', '-mod=readonly', '-trimpath', '-buildvcs=false', '-ldflags=-s -w -H=windowsgui -X github.com/egoist/mygo.production=1', '-o', str(exe), '.']
    with (work / 'desktop-build.log').open('w', encoding='utf-8') as log:
        subprocess.run(go_cmd, cwd=shell, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    # Console smoke binary uses the identical source and embedded backend.
    console = destination / 'NegoAgent-v2.0-check.exe'
    with (work / 'desktop-check-build.log').open('w', encoding='utf-8') as log:
        subprocess.run([str(go), 'build', '-mod=readonly', '-trimpath', '-buildvcs=false', '-ldflags=-s -w -X github.com/egoist/mygo.production=1', '-o', str(console), '.'], cwd=shell, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    artifacts = {exe.name: digest(exe), console.name: digest(console)}
    if acceptance:
        test_exe = destination / 'NegoAgent-v2.0-acceptance.exe'
        with (work / 'desktop-acceptance-build.log').open('w', encoding='utf-8') as log:
            subprocess.run([str(go), 'build', '-tags=acceptance', '-mod=readonly', '-trimpath', '-buildvcs=false',
                            '-ldflags=-s -w -H=windowsgui -X github.com/egoist/mygo.production=1', '-o', str(test_exe), '.'],
                           cwd=shell, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
        artifacts[test_exe.name] = digest(test_exe)
    # Deliver the exact inputs, including reproducibility and recovery helpers.
    shutil.copytree(snapshot, destination / 'source')
    for folder in ('docs', 'scenarios'):
        if (snapshot / folder).is_dir():
            shutil.copytree(snapshot / folder, destination / folder)
    shutil.copy2(snapshot / 'docs/runtime-paths.md', destination / '运行路径与构建说明.md')
    manifest = {
        'app_version': APP_VERSION, 'built_at': datetime.now(timezone.utc).isoformat(),
        'workspace': str(paths.workspace), 'git_base': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, env=env, text=True).strip(),
        'python': sys.version, 'pyinstaller': importlib.metadata.version('pyinstaller'),
        'go': subprocess.check_output([str(go), 'version'], cwd=ROOT, env=env, text=True).strip(),
        'runtime_sha256': digest(payload),
        'runtime_archive': {'path': str(payload), 'sha256': digest(payload)},
        'source_manifest_sha256': digest(snapshot / 'source-manifest.json'),
        'schema_version': '4', 'legacy_only_schema_version':'3', 'scenario_schema_version':'2', 'protocol_version': 'continuous_v2.1',
        'supported_protocols':['continuous_v2','continuous_v2.1'], 'view_version':'cursor_view_v1.1',
        'source_snapshot': str(snapshot), 'source_files': source_hashes,
        'artifacts': artifacts, 'acceptance_build_included': acceptance,
        'commands': [command, go_cmd], 'validation': 'build only; smoke and desktop interaction must be recorded separately',
    }
    manifest['delivery_files'] = {path.relative_to(destination).as_posix(): digest(path)
                                  for path in sorted(destination.rglob('*')) if path.is_file()}
    json_write(destination / 'build-manifest.json', manifest)
    print(json.dumps({'desktop': str(exe), 'smoke_exe': str(console), 'manifest': str(destination / 'build-manifest.json'), 'work': str(work)}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', help='Workspace for build outputs and caches; defaults to NEGO_WORKSPACE or the repository directory')
    parser.add_argument('--prepare-modules', action='store_true')
    parser.add_argument('--backend-only', action='store_true')
    parser.add_argument('--tag')
    parser.add_argument('--acceptance', '--with-acceptance', action='store_true', help='Also compile a separately named native UI test executable; normal EXE has no bridge')
    args = parser.parse_args()
    paths = RuntimePaths.create(args.workspace or os.environ.get('NEGO_WORKSPACE') or ROOT, 'data/build-v2')
    env = environment(paths)
    if args.prepare_modules:
        go = prepare_go(env)
        prepare_modules(go, paths, env)
        print(go)
    else:
        build(paths, env, backend_only=args.backend_only, tag=args.tag, acceptance=args.acceptance)


if __name__ == '__main__':
    main()
