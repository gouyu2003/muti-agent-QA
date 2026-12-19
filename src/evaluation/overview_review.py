"""Paginated access to compact result records, independent of the raw trace files."""
from collections import Counter, defaultdict
from functools import lru_cache
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import mmlu_pro
from .analysis_sources import require
from .overview import BROKEN, Selection, _stamp, matrix, source
from .platform_review import readonly
from .preliminary_analysis import route_summary


class Diagnostics(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: str
    method: str = ''
    label: str = ''
    search: str = ''
    view: Literal['first', 'retry', 'all'] = 'first'
    qid: str = ''
    run: str = ''
    repeat: int | None = Field(default=None, ge=0)
    attempt: int | None = Field(default=None, ge=1)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


def _hot(row, attempt, repeat):
    labels = set(row.get('labels') or [])
    if row['status'] != 'completed':
        labels.add('runtime_' + row['status'])
        labels.discard('answer_mismatch')
    elif (row.get('scores') or {}).get('em') == 0:
        labels.add('answer_mismatch')
    scores = row.get('scores') or {}
    if row['status'] == 'failed' and not scores:
        scores = dict.fromkeys(('em', 'f1', 'sp_em', 'sp_f1', 'joint_em', 'joint_f1'), 0)
    return dict(qid=row['sample_id'], method=row['method_id'], repeat=repeat, attempt=attempt,
                run=row.get('run_id'), question=row.get('question'), answer=row.get('answer'),
                status=row['status'], gold=(row.get('gold') or {}).get('answer'), scores=scores,
                evidence=row.get('predicted_supporting_facts'), labels=sorted(labels))


def _fixed(qid, method, state, question, gold, result, multiple):
    rounds = result.get('scores', []) if multiple else []
    score = (rounds[-1] if rounds else {}) if multiple else result.get('scores', {}).get('fixed', {})
    labels = []
    if state != 'completed':
        labels.append('runtime_' + state)
    else:
        if score.get('correct') == 0:
            labels.append('answer_mismatch')
        if score.get('parse_failure') or score.get('prediction') is None:
            labels.append('parse_failure')
        if score.get('truncated'):
            labels.append('truncated')
        if len(rounds) > 1 and rounds[0].get('prediction') != score.get('prediction'):
            labels.append('round_changed')
    return dict(qid=str(qid), method=method, status=state, question=question, gold=gold, repeat=result.get('repeat', 0),
                attempt=1, run=None, scores={'accuracy': score.get('correct')}, answer=score.get('prediction'),
                labels=labels, rounds=rounds)


@lru_cache(maxsize=6)
def _records(root, key, stamp):
    if key.startswith('archive_'):
        with readonly(root / 'platform.sqlite3') as db:
            return [_hot(r, r['attempt'], r['repeat']) for raw, in db.execute(
                'SELECT document FROM cli_results WHERE archive_id=? ORDER BY position', (key,)) for r in [json.loads(raw)]]
    if key.startswith('eval_'):
        path = root / 'jobs' / key / 'tasks.sqlite3'
        if not path.exists():
            return []
        with readonly(path) as db:
            return [_hot(json.loads(raw), attempt, repeat) for raw, attempt, repeat in db.execute("""
                SELECT a.result_json,a.attempt,t.repeat FROM attempts a JOIN tasks t USING(task_id)
                WHERE a.result_json IS NOT NULL ORDER BY t.task_id,a.attempt""")]
    if key.startswith('mmlu_'):
        with readonly(root / 'mmlu-pro/jobs.sqlite3') as db:
            _, profile = mmlu_pro._job(db, key)
            bank = {r['question_id']: r for r in profile['manifest']['records']}
            return [_fixed(q, m, state, mmlu_pro.question_text(bank[q]), bank[q]['answer'], json.loads(raw or '{}'), True)
                    for q, m, state, raw in db.execute("""SELECT qid,method,state,result FROM tasks
                    WHERE job_id=? AND state NOT IN ('pending','running') ORDER BY rowid""", (key,))]
    with readonly(root / 'gsm8k' / key / 'core/results.sqlite3') as db:
        return [_fixed(r['qid'], r['method'], r['status'], r['question'], r['gold'], r, False)
                for raw, in db.execute('SELECT result_json FROM tasks WHERE result_json IS NOT NULL')
                for r in [json.loads(raw)]]


def _routes(store, key, rows):
    events = defaultdict(list)
    path = store.job_directory(key) / 'runs.sqlite3'
    with readonly(path) as db:
        for run, raw in db.execute("""SELECT run_id,payload_json FROM trace_events
                WHERE event_type='route_decided' ORDER BY run_id,sequence"""):
            event = json.loads(raw)
            if event.get('subquestion_routes'):
                events[run].append(event)
    enhanced = []
    for row in rows:
        if row['run'] not in events:
            enhanced.append(row)
            continue
        item = dict(row, id=row['qid'], run_id=row['run'], calls=None, tokens=None, duration=None)
        paths = route_summary([item], {row['run']: events[row['run']]})['items'][0]['paths']
        enhanced.append(dict(row, labels=row['labels'] + ['route_' + p for p in paths]))
    return enhanced


def diagnostics(store, query):
    s = source(store, query.source)
    require(not query.method or query.method in s['methods'], '实验中不存在该方法。')
    rows = _records(store.root, s['id'], tuple(_stamp(store.root)))
    warning = None
    if (s['kind'] == 'job' and not query.run and not query.qid and
            any(c['protocol'] == 'subquestion_adaptive' for c in s['configs'].values())):
        try:
            rows = _routes(store, s['id'], rows)
        except BROKEN:
            warning = '分流轨迹缺失或不完整，仅显示已保存的评分和诊断。'
    rows = [r for r in rows if (query.view == 'all' or (query.view == 'first') == (r['attempt'] == 1))
            and (query.repeat is None or r['repeat'] == query.repeat)
            and (query.attempt is None or r['attempt'] == query.attempt)
            and (not query.run or query.run == r['run']) and (not query.qid or query.qid == r['qid'])
            and (not query.search or query.search.casefold() in f"{r['qid']} {r['question']} {r['answer']}".casefold())]
    methods = defaultdict(Counter)
    for r in rows:
        methods[r['method']].update(r['labels'])
        methods[r['method']]['total'] += 1
    if query.method:
        rows = [r for r in rows if r['method'] == query.method]
    counts = Counter(label for r in rows for label in r['labels'])
    total = len(rows)
    completed = sum(r['status'] == 'completed' for r in rows)
    failed = sum(r['status'] == 'failed' for r in rows)
    if query.label:
        rows = [r for r in rows if query.label in r['labels']]
    return dict(items=rows[query.offset:query.offset + query.limit], total=len(rows), count=total,
                completed=completed, failed=failed, counts=dict(counts), methods={m: dict(c) for m, c in methods.items()},
                warning=warning)


class PairQuery(Selection):
    repeat: int = Field(default=0, ge=0)
    outcome: Literal['', 'both', 'left', 'right', 'neither', 'unknown'] = ''
    offset: int = Field(default=0, ge=0)


def pairs(store, query):
    require(len(query.targets) == 2, '请选择两条记录。')
    rows = matrix(store, query)['items']
    require(len(rows) == 2 and rows[0]['cohort'] == rows[1]['cohort'], '请选择相同题单、用途的两条不同记录。')
    cols = []
    for row in rows:
        records = [r for r in _records(store.root, row['source'], tuple(_stamp(store.root)))
                   if r['method'] == row['method'] and r['repeat'] == query.repeat and r['attempt'] == 1]
        col = {r['qid']: r for r in records}
        require(len(col) == len(records) == row['config']['count'], '作答有重复或缺失。')
        cols.append(col)
    left, right = cols
    require(left.keys() == right.keys(), '题目集合不一致。')
    counts, matched = Counter(), []
    for qid, a in left.items():
        b = right[qid]
        require(a['question'].strip() == b['question'].strip() and a['gold'] == b['gold'], '题面或标准答案冲突。')
        x, y = [r['scores'].get('em', r['scores'].get('accuracy')) for r in (a, b)]
        outcome = 'unknown' if None in (x, y) else 'both' if x and y else 'left' if x else 'right' if y else 'neither'
        counts[outcome] += 1
        if not query.outcome or query.outcome == outcome:
            matched.append(dict(left=a, right=b))
    return dict(items=matched[query.offset:query.offset + 10], total=len(matched), counts=dict(counts))


def gsm_trace(store, key, qid, method, repeat):
    s = source(store, key)
    require(s['kind'] == 'gsm' and method in s['methods'], '无效的复现实验。')
    with readonly(store.root / 'gsm8k' / key / 'core/results.sqlite3') as db:
        return dict(items=[dict(agent=r['agent'], round=r['round'], status=r['status'], attempt=r['attempt'],
                                request=json.loads(r['request_json']), response=json.loads(r['response_json'] or 'null'),
                                error=json.loads(r['error_json'] or 'null'), duration_ms=r['duration_ms'])
                           for r in db.execute('SELECT * FROM calls WHERE task_key=? ORDER BY rowid',
                                               (f'{method}:{repeat}:{qid}',))])
