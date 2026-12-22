"""Offline snapshot of a quiescent installation. Writes only into a new external directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from zipfile import ZipFile

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
SKIP = {'.git', '.venv', 'venv', '__pycache__', '.pytest_cache', 'node_modules'}
SIDE = ('-shm', '-wal', '-journal')
SENSITIVE = re.compile(rb'sk-[a-zA-Z0-9_-]{28,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')


def save(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf8')


def roots(core, extra):
    env = {**dotenv_values(ROOT / '.env'), **os.environ}
    dirs = {
        'evaluations': Path(env.get('MAQA_EVALUATIONS_DIR') or ROOT / 'data/evaluations'),
        'cli': Path(env.get('MAQA_EXPERIMENTS_DIR') or ROOT / 'data/experiments'),
        'core': core, 'platform': ROOT,
    }
    for i, path in enumerate(extra):
        dirs[f'extra{i}'] = path
    for key in ('MAQA_MMLU_PRO_MANIFEST_DIR', 'GSM_REPRO_REFERENCE_ENDPOINT',
                'GSM_REPRO_FORMAL_CONFIG', 'GSM_REPRO_CONDITIONS', 'GSM_REPRO_CONFIG'):
        if env.get(key):
            dirs[key] = Path(env[key])
    return {k: v.resolve(strict=True) for k, v in dirs.items()}


def enumerate_files(dirs):
    result = {}
    for label, root in dirs.items():
        if label == 'platform':
            entries = [root / name for name in ('src', 'backend', 'main.py', 'system-design', 'experiments',
                       'docs', 'frontend/src', 'frontend/package.json', 'frontend/package-lock.json',
                       'data/systems', 'data/knowledge', 'data/protocols', 'data/experiments/mmlu-pro')]
            entries.extend(root.glob('requirements*.txt'))
        else:
            entries = [root]
        while entries:
            f = entries.pop()
            if f.name in SKIP or f.name.startswith('.env') or f.suffix in ('.pyc', '.pem', '.key'):
                continue
            if f.is_symlink() or f.is_junction():
                raise ValueError(f'Unresolved link: {f}')
            if f.is_dir():
                entries.extend(f.iterdir())
                continue
            if not f.exists() and label == 'platform':
                continue
            stat = f.stat()
            if f.name.endswith(SIDE):
                if not f.name.endswith('-shm') and stat.st_size:
                    raise RuntimeError(f'Non-empty SQLite journal. Wait for a clean checkpoint: {f}')
                continue
            name = f.relative_to(root).as_posix() if root.is_dir() else f.name
            result[f'{label}/{name}'] = (f, stat.st_size, stat.st_mtime_ns)
    return result


def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def scan(stream, path, secrets):
    h = hashlib.sha256()
    tail = b''
    while chunk := stream.read(2**20):
        h.update(chunk)
        block = tail + chunk
        if any(key in block for key in secrets) or (b'sk-' in block or b'PRIVATE KEY' in block) and SENSITIVE.search(block):
            raise RuntimeError(f'Possible credential, snapshot stopped: {path}')
        tail = block[-2048:]
    return h.hexdigest()


def check_db(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError(f'SQLite integrity failure: {path}')
        return {name: db.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
                for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def snapshot(target, dirs):
    if any(target.is_relative_to(v) for v in dirs.values()):
        raise ValueError('Use a directory outside all repositories and data roots')
    target.mkdir(parents=True, exist_ok=False)
    objects = target / 'objects'
    objects.mkdir()
    env = {**dotenv_values(ROOT / '.env'), **os.environ}
    secrets = [v.encode() for k, v in env.items() if k.endswith(('API_KEY', 'ACCESS_TOKEN')) and v and len(v) >= 12]
    before = enumerate_files(dirs)
    print('Sources', len(before), 'bytes', sum(item[1] for item in before.values()), flush=True)
    index = {}
    for n, (name, (src, size, _)) in enumerate(sorted(before.items())):
        with src.open('rb') as stream:
            sha = scan(stream, src, secrets)
        obj = objects / sha
        if not obj.exists():
            if src.suffix == '.zip':
                with ZipFile(src) as archive:
                    for item in archive.infolist():
                        if Path(item.filename).name == '.env':
                            raise ValueError(f'Embedded .env in {src}')
                        with archive.open(item) as f:
                            scan(f, src, secrets)
            shutil.copyfile(src, obj)
            if file_hash(obj) != sha:
                raise ValueError(f'Snapshot changed: {src}')
        index[name] = dict(size=size, sha256=sha)
        if n % 3000 == 0:
            print(n, name[:65], flush=True)
    if before != enumerate_files(dirs):
        raise ValueError('Source changed while copying')
    save(target / 'index.json', dict(roots={k: str(v) for k, v in dirs.items()}, files=index))
    restore(target, target / 'restore')
    if before != enumerate_files(dirs):
        raise ValueError('Source changed during verification')
    save(target / 'stable.json', dict(index_sha256=file_hash(target / 'index.json'), files=len(index),
                                     interpreter=sys.executable, python=sys.version))


def extended(path):
    if os.name == 'nt' and len(str(path)) >= 240 and not str(path).startswith('\\\\?\\'):
        return Path('\\\\?\\' + str(path))
    return path


def restore(target, output):
    index = json.loads((target / 'index.json').read_bytes())
    output.mkdir(parents=True, exist_ok=False)
    dbs = {}
    def recover(pair):
        name, item = pair
        path = Path(name)
        if path.anchor or '..' in path.parts or ':' in name or not re.fullmatch('[a-f0-9]{64}', item['sha256']):
            raise ValueError('Unsafe index')
        dest = extended(output / path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(target / 'objects' / item['sha256'], dest)
        if file_hash(dest) != item['sha256']:
            raise ValueError(f'Invalid restored file: {name}')
        if dest.suffix == '.sqlite3':
            return name, check_db(dest)
    with ThreadPoolExecutor(6) as pool:
        for result in pool.map(recover, index['files'].items()):
            if result:
                dbs[result[0]] = result[1]
    save(output / 'checks.json', dict(verified=len(index['files']), databases=dbs))
    print('Restored', len(index['files']), 'files and checked', len(dbs), 'databases', flush=True)


def verify_sources(target):
    index = json.loads((target / 'index.json').read_bytes())
    dirs = {k: Path(v) for k, v in index['roots'].items()}
    before = enumerate_files(dirs)
    if set(before) != set(index['files']):
        raise ValueError('Source inventory changed')
    def verify(name):
        if file_hash(before[name][0]) != index['files'][name]['sha256']:
            raise ValueError(f'Source changed: {name}')
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(verify, before))
    if before != enumerate_files(dirs):
        raise ValueError('Sources changed during verification')
    save(target / 'stable.json', dict(index_sha256=file_hash(target / 'index.json'), files=len(before),
                                     interpreter=sys.executable, python=sys.version))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path)
    parser.add_argument('--core', type=Path)
    parser.add_argument('--extra', type=Path, action='append', default=[])
    parser.add_argument('--restore', type=Path)
    parser.add_argument('--verify-sources', action='store_true')
    args = parser.parse_args()
    if args.restore:
        restore(args.target.resolve(), args.restore.resolve())
    elif args.verify_sources:
        verify_sources(args.target.resolve())
    elif args.core:
        snapshot(args.target.resolve(), roots(args.core, args.extra))
    else:
        parser.error('Pass --core or --restore')
