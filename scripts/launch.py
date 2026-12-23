"""Start the local platform together or one role per terminal. Ctrl+C stops."""
import argparse
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

from dotenv import dotenv_values
import httpx

from scripts.service_env import ROOT, environment, interpreters


def shared_service_token(env):
    token = env.get('MAQA_SERVICE_TOKEN', '').strip()
    if token:
        return token
    base = Path(env.get('MAQA_ENV_HOME') or ROOT / '.maqa-env').resolve()
    base.mkdir(parents=True, exist_ok=True)
    path = base / '.service-token'
    try:
        token = secrets.token_hex(32)
        with path.open('x', encoding='utf-8') as handle:
            handle.write(token)
        return token
    except FileExistsError:
        existing = path.read_text(encoding='utf-8').strip()
        if existing:
            return existing
        token = secrets.token_hex(32)
        path.write_text(token, encoding='utf-8')
        return token


def settings(*, shared_token=False):
    config = {} if os.environ.get('PYTHON_DOTENV_DISABLED') == '1' else dotenv_values(ROOT / '.env')
    env = {**{k: v for k, v in config.items() if v is not None}, **os.environ}
    for key in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV'):
        env.pop(key, None)
    env['PYTHONNOUSERSITE'] = '1'
    env['MAQA_SERVICE_TOKEN'] = shared_service_token(env) if shared_token else secrets.token_hex(32)
    for role, default in [('APP', '8000'), ('RESEARCH', '8001'), ('WEB', '5173')]:
        env.setdefault(f'MAQA_{role}_PORT', default)
    folders = {name: Path(env.get(f'MAQA_{name.upper()}_DIR') or ROOT / 'data' / name).resolve()
               for name in ('knowledge', 'protocols', 'systems', 'evaluations', 'experiments')}
    folders['runtime'] = Path(env.get('MAQA_RUN_DB_PATH') or ROOT / 'data/runtime/runs.sqlite3').resolve()
    for key, path in folders.items():
        for other, parent in folders.items():
            if key != other and path.is_relative_to(parent):
                raise ValueError(f'存储路径重叠 {key} / {other}')
    return env


def stop(child):
    if child.poll() is None:
        if getattr(child, 'marker', None):
            child.marker.unlink(missing_ok=True)
        else:
            child.terminate()
        child.wait(timeout=15)


class Platform:
    def __init__(self, *, role=None):
        self.env = settings(shared_token=role is not None)
        if role is None:
            self.app, self.research = interpreters()
        else:
            self.app = environment('application') if role == 'APP' else None
            self.research = environment('research') if role == 'RESEARCH' else None
        self.children = {}
        self.ports = {k: int(self.env[f'MAQA_{k}_PORT']) for k in ('APP', 'RESEARCH', 'WEB')}
        if len(set(self.ports.values())) != 3:
            raise ValueError('服务端口不可重复。')

    def start(self, role, *, access_log=False):
        port = self.ports[role]
        with socket.socket() as sock:
            sock.settimeout(.3)
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                raise OSError(f'{role} 端口 {port} 已被占用。')
        env = self.env.copy()
        if role == 'WEB':
            cwd = ROOT / 'frontend'
            command = ['node', 'node_modules/vite/bin/vite.js', '--strictPort', '--port', str(port)]
            env = {**os.environ, 'MAQA_APP_PORT': str(self.ports['APP'])}
            env.pop('MAQA_SERVICE_TOKEN', None)
        else:
            cwd = ROOT
            env['MAQA_ROLE'] = role.lower()
            if role == 'RESEARCH':
                # Any implicit workspace initialization stays in the research tree.
                isolated = Path(env.get('MAQA_EVALUATIONS_DIR') or ROOT / 'data/evaluations') / 'runtime'
                for name in ('knowledge', 'systems', 'protocols'):
                    env[f'MAQA_{name.upper()}_DIR'] = str(isolated / name)
                env['MAQA_RUN_DB_PATH'] = str(isolated / 'runs.sqlite3')
            python = self.app if role == 'APP' else self.research
            with tempfile.NamedTemporaryFile(delete=False, prefix='maqa-') as f:
                marker = Path(f.name)
            command = [str(python), '-B', '-m', 'scripts.serve_local', 'backend.' + role.lower() + ':app', str(port), str(marker)]
            if access_log:
                command.append('--access-log')
        self.children[role] = subprocess.Popen(command, cwd=cwd, env=env,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if role != 'WEB':
            self.children[role].marker = marker

    def wait(self, role):
        path = {'APP': '/api/v1/health', 'WEB': '/', 'RESEARCH': '/internal/ready'}[role]
        headers = {'x-maqa-service': self.env['MAQA_SERVICE_TOKEN']} if role == 'RESEARCH' else {}
        with httpx.Client(trust_env=False, timeout=3) as client:
            # Both Python services import their own dependency trees on first boot.
            timeout = 60 if role == 'WEB' else 180
            deadline = time.monotonic() + timeout
            last_error = '未收到响应'
            while time.monotonic() < deadline:
                if self.children[role].poll() is not None:
                    raise RuntimeError(f'{role} 进程已退出，请检查日志。')
                try:
                    response = client.get(f'http://127.0.0.1:{self.ports[role]}{path}', headers=headers)
                    if response.is_success:
                        return
                    last_error = f'HTTP {response.status_code}'
                except httpx.HTTPError as exc:
                    last_error = type(exc).__name__
                time.sleep(.5)
        raise RuntimeError(f'{role} 等待 {timeout} 秒后仍未就绪，最后检查结果为 {last_error}。')

    def launch(self):
        for role in self.ports:
            self.start(role)
        for role in self.ports:
            self.wait(role)
        print(f"平台已就绪 http://127.0.0.1:{self.ports['WEB']}", flush=True)

    def close(self):
        for child in reversed(list(self.children.values())):
            stop(child)


def main(argv=None):
    parser = argparse.ArgumentParser(description='启动 Multi-Agent QA 平台（默认同时启动全部三个服务）。')
    parser.add_argument('--role', choices=('app', 'research', 'web'),
                        help='只启动指定服务，便于在三个终端分别查看日志与单独重启。')
    args = parser.parse_args(argv)
    selected = args.role.upper() if args.role else None
    stack = Platform(role=selected)
    try:
        if selected:
            stack.start(selected, access_log=selected != 'WEB')
            stack.wait(selected)
            print(f"{selected} 已就绪 http://127.0.0.1:{stack.ports[selected]}", flush=True)
            child = stack.children[selected]
            while child.poll() is None:
                time.sleep(1)
            raise SystemExit(child.returncode)
        stack.launch()
        failed = set()
        while True:
            time.sleep(2)
            for role, child in stack.children.items():
                if child.poll() is not None and role not in failed:
                    print(f'{role} 已退出，其他服务保持运行。', flush=True)
                    failed.add(role)
                    if role in ('APP', 'WEB'):
                        try:
                            stack.start(role)
                            stack.wait(role)
                            print(role, '已恢复。', flush=True)
                        except (RuntimeError, OSError) as exc:
                            print(exc, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stack.close()


if __name__ == '__main__':
    main()
