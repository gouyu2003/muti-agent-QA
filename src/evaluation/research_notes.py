"""Portable research metadata. Never store question text, credentials or call transcripts."""
from contextlib import contextmanager
from threading import Lock
import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.process_lock import process_lock
from .analysis_sources import require
from .experiment_config import atomic_json, read_json
from .overview import catalog
from .overview_review import Diagnostics, diagnostics
from .platform_store import EvaluationFailure


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Reference(Strict):
    source: str = Field(pattern=r'^(eval|archive|gsm|mmlu)_[0-9a-f]{32}$')
    fingerprint: str = Field(default='', max_length=128)
    method: str = Field(default='', max_length=256)
    qid: str = Field(default='', max_length=2048)
    repeat: int = Field(default=0, ge=0)
    attempt: int = Field(default=1, ge=1)
    run: str | None = Field(default=None, max_length=256)


class Note(Strict):
    id: str = Field(default='', pattern=r'^([0-9a-f]{32})?$')
    refs: list[Reference] = Field(min_length=1, max_length=2)
    group: str = Field(default='', max_length=120)
    algorithm: str = Field(default='', max_length=200)
    version: str = Field(default='', max_length=100)
    purpose: str = Field(default='', max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    note: str = Field(default='', max_length=10000)


class Bundle(Strict):
    schema_version: Literal[1] = 1
    items: list[Note] = Field(max_length=10000)


class ImportRequest(Strict):
    data: Bundle
    preview: bool = True
    overwrite: bool = False


def _load(store):
    path = store.root / 'research/annotations.json'
    try:
        return Bundle.model_validate(read_json(path)).items if path.exists() else []
    except (ValidationError, ValueError, OSError) as exc:
        raise EvaluationFailure('科研信息文件损坏或不可读，未覆盖原文件。', 409) from exc


def resolve(note, items, local=False):
    refs = []
    for ref in note.refs:
        current = items.get(ref.source)
        if local and not ref.fingerprint and current:
            ref = ref.model_copy(update={'fingerprint': current['fingerprint']})
        require(ref.fingerprint, '缺少实验指纹。')
        if not current or current['fingerprint'] != ref.fingerprint:
            candidates = [s for s in items.values() if s['id'].split('_')[0] == ref.source.split('_')[0]
                          and s['fingerprint'] == ref.fingerprint]
            if len(candidates) != 1:
                return note, False
            current = candidates[0]
        if ref.method and ref.method not in current['methods']:
            return note, False
        refs.append(ref.model_copy(update={'source': current['id']}))
    return note.model_copy(update={'refs': refs}), True


def _identity(note):
    return tuple(sorted((r.source, r.fingerprint, r.method, r.qid, r.repeat, r.attempt, r.run or '') for r in note.refs))


def _validate_case(store, note, items):
    if not note.refs[0].method:
        require(len(note.refs) == 1 and not note.refs[0].qid and not note.refs[0].run, '实验备注不能绑定题目。')
        return
    rows = []
    for ref in note.refs:
        require(ref.qid and ref.method, '缺少题号或方法。')
        result = diagnostics(store, Diagnostics(**ref.model_dump(exclude={'fingerprint', 'run'}),
                                               run=ref.run or '', view='all'))
        require(result['total'] == 1, '无法唯一定位作答。')
        row = result['items'][0]
        require(row['run'] == ref.run, '运行标识不匹配。')
        s = items[ref.source]
        rows.append((s['questions'], s['purpose'], ref.qid, ref.repeat, row['question'].strip(), row['gold']))
    require(rows[0] == rows[-1] and (len(rows) == 1 or note.refs[0] != note.refs[-1]), '案例须为同题的不同作答。')


def listing(store, export=False):
    items = catalog(store)[0]
    resolved = [resolve(n, items) for n in _load(store)]
    return dict(schema_version=1, items=[n.model_dump() if export else dict(n.model_dump(), linked=linked)
                                         for n, linked in resolved])


_write_lock = Lock()


@contextmanager
def _annotations_lock(directory, timeout=5.0):
    deadline = time.monotonic() + timeout
    with _write_lock:
        lock = None
        while lock is None:
            cm = process_lock(directory)
            try:
                cm.__enter__()
                lock = cm
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        try:
            yield
        finally:
            lock.__exit__(None, None, None)


def merge(store, data, *, importing=False, preview=False, overwrite=False, remove=None):
    directory = store.root / 'research'
    items = catalog(store)[0]
    with _annotations_lock(directory):
        existing = [resolve(n, items)[0] for n in _load(store)]
        result = {_identity(n): n for n in existing}
        counts = dict(added=0, duplicate=0, conflict=0, unmatched=0)
        if remove:
            result = {k: n for k, n in result.items() if n.id != remove}
            require(len(result) != len(existing), '科研记录不存在。')
        for incoming in data.items:
            n, linked = resolve(incoming, items, local=not importing)
            if linked:
                _validate_case(store, n, items)
            else:
                require(importing, '来源缺失或指纹不一致。')
                counts['unmatched'] += 1
            require(all(0 < len(t) <= 120 for t in n.tags), '标签须为 1 至 120 个字符。')
            key = _identity(n)
            current = result.get(key)
            if current:
                n = n.model_copy(update={'id': current.id})
                if current == n:
                    counts['duplicate'] += 1
                    continue
                counts['conflict'] += 1
                if importing and not overwrite:
                    continue
            else:
                counts['added'] += 1
                n = n.model_copy(update={'id': uuid4().hex})
            result[key] = n
        if not preview:
            bundle = Bundle(items=list(result.values()))
            atomic_json(directory / 'annotations.json', bundle.model_dump())
    return counts
