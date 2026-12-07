"""Application-controlled writes are confined to the explicitly authorized workspace."""
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import tempfile

AUTHORIZED_WORKSPACE = Path(r'D:\AAA大三上\新建文件夹\NegoAgent仿真系统')


@dataclass(frozen=True)
class RuntimePaths:
    workspace: Path
    runtime: Path

    @classmethod
    def create(cls, workspace=None, runtime=None):
        root = Path(workspace or os.environ.get('NEGO_WORKSPACE') or AUTHORIZED_WORKSPACE).resolve()
        if root != AUTHORIZED_WORKSPACE.resolve():
            raise ValueError('workspace_not_authorized: 本交付仅允许用户指定的工作区')
        if not root.is_dir():
            raise ValueError('workspace must be an existing directory')
        candidate = Path(runtime or os.environ.get('NEGO_RUNTIME_ROOT') or root / 'data/runtime-g1.2')
        if not candidate.is_absolute():
            candidate = root / candidate
        paths = cls(root, candidate.resolve())
        paths.checked(paths.runtime)
        return paths

    def checked(self, value):
        path = Path(value)
        if not path.is_absolute():
            path = self.workspace / path
        path = path.resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError(f'write_outside_workspace: {path}')
        return path

    def directory(self, value):
        path = self.checked(value)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def activate(self):
        """Process environment only; never modifies registry or global configuration."""
        temp = self.directory(self.workspace / '.agent_tmp')
        cache = self.directory(self.workspace / '.agent_cache')
        profile = self.directory(self.runtime / 'profile')
        values = {
            'NEGO_WORKSPACE': self.workspace, 'NEGO_RUNTIME_ROOT': self.runtime,
            'TEMP': temp, 'TMP': temp, 'TMPDIR': temp,
            'APPDATA': profile / 'roaming', 'LOCALAPPDATA': profile / 'local',
            'USERPROFILE': profile, 'XDG_CACHE_HOME': cache, 'XDG_CONFIG_HOME': profile,
            'PIP_CACHE_DIR': cache / 'pip', 'PYINSTALLER_CONFIG_DIR': cache / 'pyinstaller',
            'npm_config_cache': cache / 'npm', 'PLAYWRIGHT_BROWSERS_PATH': cache / 'browsers',
            'PI_CODING_AGENT_DIR': profile / 'pi', 'GOCACHE': cache / 'go-build',
            'GOMODCACHE': cache / 'go-mod', 'GOPATH': cache / 'go', 'GOTMPDIR': temp,
        }
        for key, value in values.items():
            self.directory(value)
            os.environ[key] = str(value)
        os.environ.update(PYTHONDONTWRITEBYTECODE='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
                          NEGO_ENABLE_LIVE_TESTS=os.environ.get('NEGO_ENABLE_LIVE_TESTS', '0'),
                          GOENV='off', GOTELEMETRY='off', GOTOOLCHAIN='local')
        sys.dont_write_bytecode = True
        tempfile.tempdir = str(temp)
        return self


def isolated_temp_dir():
    return RuntimePaths.create().directory(RuntimePaths.create().workspace / '.agent_tmp')
