"""Build two local venvs offline from a verified, unchanged bootstrap environment."""
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def check(python, role):
    expected = (ROOT / 'environments' / f'{role}.lock').read_text(encoding='utf8').splitlines()
    code = 'from importlib.metadata import distributions;print(*sorted(d.name+"=="+d.version for d in distributions()),sep="\\n")'
    actual = subprocess.check_output([str(python), '-I', '-B', '-c', code], text=True).splitlines()
    if actual != expected:
        raise RuntimeError(f'{role} 依赖与锁文件不同，未自动升级或覆盖已有环境。差异 {sorted(set(actual)^set(expected))}')


def environment(role):
    base = Path(os.environ.get('MAQA_ENV_HOME') or ROOT / '.maqa-env').resolve()
    target = base / role
    exe = Path('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not target.exists():
        check(sys.executable, role)
        if sys.prefix == sys.base_prefix:
            raise RuntimeError('请使用项目 venv 启动。')
        staging = base / (role + '-' + uuid4().hex[:8])
        venv.EnvBuilder(with_pip=False).create(staging)
        site = Path('Lib/site-packages') if os.name == 'nt' else Path(f'lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages')
        source = Path(sys.prefix) / site
        def copy(item):
            if item.is_dir():
                shutil.copytree(item, staging / site / item.name, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            else:
                shutil.copyfile(item, staging / site / item.name)
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(copy, source.iterdir()))
        check(staging / exe, role)
        staging.rename(target)
    check(target / exe, role)
    return target / exe


def interpreters():
    app, research = environment('application'), environment('research')
    if app.parent.resolve() == research.parent.resolve():
        raise RuntimeError('服务解释器目录重叠。')
    return app, research


if __name__ == '__main__':
    print(*interpreters(), sep='\n')
