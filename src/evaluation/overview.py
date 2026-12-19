"""Read-only, cross-run evaluation catalogue. No runner initialisation or reconciliation."""
from collections import defaultdict
from functools import lru_cache
import json
import re
import sqlite3
from statistics import fmean
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .analysis_sources import AnalysisStore, hot_info, mmlu_rows, require
from . import mmlu_pro
from .experiment_config import digest, read_json
from .platform_review import readonly
from .platform_store import EvaluationFailure

QUALITY = ('em', 'f1', 'sp_em', 'sp_f1', 'joint_em', 'joint_f1', 'accuracy')
COST = ('calls', 'tokens', 'duration')
USAGE = dict(zip(COST, ('llm_call_count', 'total_tokens', 'duration_ms')))
BROKEN = (EvaluationFailure, sqlite3.Error, KeyError, TypeError, AttributeError, OSError, ValueError, IndexError)


def question_key(qid, question, gold, group, facts):
    return digest([str(qid), question.strip(), gold, group, sorted(facts or [])])


def _hot_set(store, key, doc, info, ids):
    require(ids and len(set(ids)) == len(ids), '重复题号或空题单')
    if info['kind'] == 'job':
        return digest(sorted(question_key(r['_id'], r['question'], r.get('answer'), r.get('type'),
                                          r.get('supporting_facts')) for r in doc['records']))
    # The CLI manifest stores only IDs. Check all first-attempt identities before grouping.
    questions, seen, fingerprints = {}, set(), []
    with store.connection() as db:
        for raw, in db.execute('SELECT document FROM cli_results WHERE archive_id=? ORDER BY position', (key,)):
            row = json.loads(raw)
            fingerprints.append(digest(row))
            if row['attempt'] != 1:
                continue
            qid, gold = row['sample_id'], row['gold']
            item = (qid, row['method_id'], row['repeat'])
            sig = question_key(qid, row['question'], gold['answer'], row['type'], gold['supporting_facts'])
            require(item not in seen and questions.setdefault(qid, sig) == sig, '历史题单冲突')
            seen.add(item)
    require(digest([doc['source_files'], fingerprints]) == doc['fingerprint'], '历史结果指纹不一致')
    require(seen == {(q, m, i) for q in ids for m in info['methods'] for i in range(info['repeats'])},
            '历史题单缺失')
    return digest(sorted(questions.values()))


def _metric(values, coverage, failed=0, superseded=0):
    return dict(values=values, coverage=coverage, failed=failed, superseded=superseded)


def _reported(method):
    values, coverage = {}, {}
    for field, score in method['scores'].items():
        values[field], coverage[field] = score.get('value'), score.get('scored', 0)
    for field, original in USAGE.items():
        usage = method['usage'].get(original) or {}
        values[field], coverage[field] = usage.get('mean_reported'), usage.get('reported', 0)
    return _metric(values, coverage, method['statuses'].get('failed', 0))


def _bench_metric(records):
    values, coverage = {}, {}
    for k in ('accuracy', *COST):
        known = [r[k] for r in records if r.get(k) is not None]
        values[k], coverage[k] = fmean(known) if known else None, len(known)
    return _metric(values, coverage, sum(r['status'] == 'failed' for r in records),
                   sum(r.get('superseded', 0) for r in records))


def _base(key, kind, name, state, fingerprint, methods, purpose, count, repeats, fake=False):
    return dict(id=key, kind=kind, name=name, state=state, fingerprint=fingerprint,
                methods=methods, count=count, repeats=repeats, purpose=purpose, fake=fake,
                primary='accuracy', context='closed_book', retrieval=None, top_k=None, metrics={},
                configs={}, totals={}, wall=None, done=0, failed=0, planned=count * repeats * len(methods))


def _hot(store, key, name, state, doc):
    require(digest({k: v for k, v in doc.items() if k != 'sha256'}) == doc['sha256'], '冻结记录校验失败')
    info, ids = hot_info(key, doc, name)
    cli = info['kind'] == 'archive'
    cfg = doc['config'] if cli else doc['request']
    source = _base(key, info['kind'], info['name'], state, doc['fingerprint'] if cli else doc['sha256'],
                   info['methods'], info['purpose'], len(ids), info['repeats'])
    source.update(dataset='HotpotQA' if cli or all(r.get('type') in ('bridge', 'comparison') and r.get('supporting_facts')
                                                  for r in doc['records']) else doc['bank']['name'],
                  bank=info['name'] if cli else doc['bank']['name'], context=cfg.get('context_mode', 'question_context'),
                  retrieval=cfg.get('retrieval_mode'), top_k=info['top_k'], primary=cfg.get('primary_metric', 'f1'),
                  questions=_hot_set(store, key, doc, info, ids))
    if cli:
        report = doc['view']['report']
        provenance = doc['provenance']
        sessions = doc['original_report'].get('sessions') or []
        if sessions and all(s.get('wall_seconds') is not None for s in sessions):
            source['wall'] = sum(s['wall_seconds'] for s in sessions)
        counts = doc['view']['progress']
        identity = provenance['identity']
    else:
        folder = store.root / 'jobs' / key
        path = folder / 'summary.json'
        report = read_json(path) if path.is_file() else {}
        identity = doc.get('identity', {})
        counts = {}
        ledger = folder / 'tasks.sqlite3'
        if ledger.is_file():
            with readonly(ledger) as db:
                counts = dict(db.execute('SELECT status,count(*) FROM attempts WHERE attempt=1 AND result_json IS NOT NULL GROUP BY status'))
        elif state == 'completed':
            raise ValueError('missing ledger')
    source['done'], source['failed'] = counts.get('completed', 0), counts.get('failed', 0)
    source['totals'] = {k: (report.get('all_attempt_usage', {}).get(v) or {}).get('reported_total')
                        for k, v in USAGE.items()}
    for method in info['methods']:
        model = cfg.get('model') or {}
        definition = doc.get('definitions', {}).get(method, {})
        snap = definition.get('snapshot', {})
        spec = (snap.get('protocol_plan') or {}).get('spec') or {}
        agents = list(snap.get('agents', {}).values())
        effective = [a.get('model_config') or {} for a in agents]
        config = dict(model=model.get('name'), temperature=model.get('temperature'), max_tokens=model.get('max_tokens'),
                      output_retries=model.get('output_retries'), execution=snap.get('execution_mode', cfg.get('execution_mode')),
                      limits=spec.get('limits', cfg.get('limits')), retrieval_retries=cfg.get('retrieval_retries'), plan_retries=cfg.get('plan_retries'),
                      code=identity.get('source_sha256'), prompts=digest(identity['templates']) if identity.get('templates') else None,
                      manifest=provenance.get('manifest_sha256') if cli else (doc.get('manifest') or {}).get('sha256'),
                      scoring=doc['original_report'].get('scoring_source_sha256') if cli else identity.get('source_sha256'),
                      version=snap.get('system_version'), protocol=spec.get('family') or method,
                      agents=len(agents) or (cfg.get('expert_count') if method in ('lead','debate','multi_expert') else None),
                      method_hash=provenance.get('method_hashes', {}).get(method)
                      if cli else definition.get('sha256'), sources=digest(snap['sources']) if snap.get('sources') else None)
        if effective and not model:
            for field in ('model_name', 'temperature', 'max_tokens'):
                unique = sorted({str(a[field]) for a in effective if a.get(field) is not None})
                config['model' if field == 'model_name' else field] = ', '.join(unique) or None
        if agents:
            config['agent_prompts'] = digest([a.get('system_prompt') for a in effective])
            config['retrieval'] = snap.get('retrieval_mode') or source['retrieval']
            top = sorted({a['retrieval_config']['top_k'] for a in agents if (a.get('retrieval_config') or {}).get('top_k')})
            if top:
                config['top_k'] = top[0] if len(top) == 1 else top
        if method in ('lead', 'debate'):
            config['rounds'] = cfg.get(method + '_rounds')
        source['configs'][method] = config
        if state == 'completed' and report.get('complete') and source['done'] + source['failed'] == source['planned']:
            source['metrics'][method] = _reported(report['methods'][method])
    if state == 'completed':
        require(len(source['metrics']) == len(info['methods']), '完整结果缺失')
    return source


def _mmlu(store, db, key, name, state, profile):
    manifest = profile['manifest']
    methods = {m: m.title() for m in profile['methods']}
    records = manifest['records']
    source = _base(key, 'mmlu', name, state, profile['profile_sha256'], methods, manifest['purpose'],
                   len(records), 1, profile['fake'])
    model = profile['model']
    counts = dict(db.execute('SELECT state,count(*) FROM tasks WHERE job_id=? GROUP BY state', (key,)))
    source.update(dataset='MMLU-Pro', bank=profile['selection'], questions=manifest['manifest_sha256'],
                  done=counts.get('completed', 0), failed=counts.get('failed', 0))
    for m in methods:
        source['configs'][m] = dict(model=model['model'], temperature=model.get('temperature'), max_tokens=model.get('max_tokens'),
                                    code=profile.get('code_sha256'), scoring=profile['scoring'], protocol=m,
                                    manifest=manifest['manifest_sha256'], seed=model.get('seed_base'),
                                    agents=mmlu_pro.METHODS[m][0], rounds=mmlu_pro.METHODS[m][1])
    if state == 'completed':
        for m, col in mmlu_rows(store, key).items():
            source['metrics'][m] = _bench_metric([dict(r, accuracy=r['scores']['em']) for r in col.values()])
    calls, tokens = db.execute("""SELECT count(*),sum(json_extract(response,'$.usage.prompt_tokens')+
        json_extract(response,'$.usage.completion_tokens')) FROM
        (SELECT response FROM calls WHERE job_id=? UNION ALL SELECT response FROM superseded_calls WHERE job_id=?)""",
                               (key, key)).fetchone()
    source['totals'] = dict(calls=calls, tokens=tokens)
    return source


def _gsm(folder):
    meta = read_json(folder / 'platform.json')
    core = folder / 'core'
    p = read_json(core / 'profile.json')
    cfg = p['config']
    methods = {m: m.title() for m in cfg['methods']}
    purpose = {'formal': 'evaluation', 'debug': 'smoke', 'calibration': 'development'}.get(meta['selection'], 'development')
    src = _base(folder.name, 'gsm', meta['name'], meta['state'], p['profile_sha256'], methods, purpose,
                len(p['selection']), cfg.get('repeats', 1), meta['fake'])
    require(len(set(p['selection'])) == src['count'], '重复题号')
    src.update(dataset='GSM8K', bank=meta['selection'], questions=digest([p['manifest_sha256'], sorted(p['selection'])]))
    with readonly(core / 'results.sqlite3') as db:
        counts = dict(db.execute('SELECT status,count(*) FROM tasks GROUP BY status'))
        src.update(done=counts.get('completed', 0), failed=counts.get('failed', 0))
        calls = {key: (n, tokens if n == reported else None) for key, n, tokens, reported in db.execute("""
            SELECT task_key,count(*),sum(t),count(t) FROM (SELECT task_key,
            coalesce(json_extract(response_json,'$.usage.total_tokens'),
                     json_extract(response_json,'$.usage.prompt_tokens')+json_extract(response_json,'$.usage.completion_tokens')) t
            FROM calls) GROUP BY task_key""")}
        rows = defaultdict(list)
        for raw, in db.execute('SELECT result_json FROM tasks WHERE result_json IS NOT NULL'):
            r = json.loads(raw)
            n, tokens = calls.get(f"{r['method']}:{r['repeat']}:{r['qid']}", (None, None))
            rows[r['method']].append(dict(status=r['status'], accuracy=r['scores']['fixed'].get('correct'),
                                          duration=r.get('duration_ms'), calls=n, tokens=tokens))
    report = read_json(core / 'report.json') if (core / 'report.json').exists() else {}
    src['totals'] = dict(calls=sum(v[0] for v in calls.values()), tokens=report.get('usage', {}).get('total_tokens'))
    for m in methods:
        src['configs'][m] = dict(model=cfg['model'], temperature=cfg.get('temperature'), max_tokens=cfg.get('max_tokens'),
                                 code=digest(p['identity']), scoring=p['scoring_version'], prompts=p.get('prompt_sha256'),
                                 manifest=p['manifest_sha256'], protocol=m, seed=cfg.get('seed_base'),
                                 agents=p['methods'][m]['agents'], rounds=p['methods'][m]['rounds'])
        if src['state'] == 'completed' and report.get('complete') and len(rows[m]) == src['count'] * src['repeats']:
            metric = _bench_metric(rows[m])
            fixed = report['methods'][m]['metrics']['fixed']
            metric['values']['accuracy'] = fixed['accuracy']
            metric['coverage']['accuracy'] = fixed['scored']
            src['metrics'][m] = metric
    return src


def _stamp(root):
    for pattern in ('platform.sqlite3*', 'jobs/*/summary.json', 'jobs/*/tasks.sqlite3*',
                    'mmlu-pro/jobs.sqlite3*', 'gsm8k/*/platform.json', 'gsm8k/*/core/*.json',
                    'gsm8k/*/core/results.sqlite3*'):
        for p in sorted(root.glob(pattern)):
            if not p.name.endswith('-shm') and p.is_file():
                st = p.stat()
                yield str(p), st.st_mtime_ns, st.st_size


@lru_cache(maxsize=4)
def _catalog(root, stamp):
    store = AnalysisStore(root)
    items, warnings, archived = {}, [], set()

    def collect(key, build):
        try:
            require(re.fullmatch(r'(eval|archive|mmlu|gsm)_[0-9a-f]{32}', key), '标识无效')
            s = build()
            s['archived'] = key in archived
            s['model'] = ' / '.join(sorted({str(c['model']) for c in s['configs'].values() if c['model']}))
            s['eligible'] = (not s['fake'] and not s['archived'] and s['state'] == 'completed'
                             and s['purpose'] in ('development', 'evaluation') and bool(s['metrics']))
            items[key] = s
        except BROKEN:
            warnings.append(f'{key} 数据缺失或不一致，已跳过该记录。')

    if (root / 'platform.sqlite3').exists():
        try:
            with store.connection() as db:
                archived.update(r[0] for r in db.execute('SELECT job_id FROM job_catalog WHERE archived=1'))
                for key, name, state, raw in db.execute('SELECT id,name,status,document FROM jobs ORDER BY created_at DESC'):
                    collect(key, lambda: _hot(store, key, name, state, json.loads(raw)))
                for key, raw in db.execute('SELECT id,document FROM cli_archives ORDER BY created_at DESC'):
                    collect(key, lambda: _hot(store, key, None, json.loads(raw)['view']['status'], json.loads(raw)))
        except BROKEN:
            warnings.append('平台目录读取异常，请检查评测数据库。')
    path = root / 'mmlu-pro/jobs.sqlite3'
    if path.exists():
        try:
            with readonly(path) as db:
                for key, name, state, raw in db.execute('SELECT id,name,state,profile FROM jobs ORDER BY rowid DESC'):
                    collect(key, lambda: _mmlu(store, db, key, name, state, json.loads(raw)))
        except BROKEN:
            warnings.append('MMLU-Pro 数据库读取异常。')
    for folder in sorted((root / 'gsm8k').glob('gsm_*')):
        if folder.is_dir() and not folder.is_symlink():
            collect(folder.name, lambda: _gsm(folder))
    return items, warnings


_load_lock = Lock()


def catalog(store):
    # Sources, annotations and history may all be requested during the first render.
    with _load_lock:
        return _catalog(store.root, tuple(_stamp(store.root)))


def source(store, key):
    item = catalog(store)[0].get(key)
    if not item:
        raise EvaluationFailure('实验不存在或数据不完整。', 404)
    return item


def sources(store):
    items, warnings = catalog(store)
    return dict(items=[{k: v for k, v in s.items() if k not in ('configs', 'metrics')} for s in items.values()],
                warnings=warnings)


def history(store, ids, offset, limit, order, descending):
    items = catalog(store)[0]
    rows = [items[k] for k in (ids.split(',') if ids is not None else items) if k in items]
    if order:
        rows.sort(key=lambda r: r[order], reverse=descending)
    return dict(total=len(rows), items=rows[offset:offset + limit])


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    targets: list[str] = Field(max_length=1000)


class Costs(Selection):
    quality: Literal['accuracy', 'em', 'f1', 'sp_f1', 'joint_f1']
    cost: Literal['tokens', 'duration', 'calls']
    budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)


def config_for(s, method):
    return {**{k: s[k] for k in ('dataset', 'bank', 'purpose', 'count', 'questions', 'repeats',
                                 'context', 'retrieval', 'top_k')}, **s['configs'][method]}


def config_diff(store, query):
    require(len(query.targets) == 2, '请选择两条记录。')
    configs = []
    for target in query.targets:
        key, _, method = target.partition(':')
        s = source(store, key)
        require(method in s['methods'], '方法不存在。')
        configs.append(config_for(s, method))
    return dict(items=[dict(field=k, left=configs[0].get(k), right=configs[1].get(k),
                            different=configs[0].get(k) != configs[1].get(k))
                       for k in dict.fromkeys([*configs[0], *configs[1]])])


def matrix(store, query):
    items = catalog(store)[0]
    rows = []
    for target in dict.fromkeys(query.targets):
        key, _, m = target.partition(':')
        s = items.get(key)
        require(s and m in s['methods'], '实验来源已变化，请刷新。')
        if m not in s['metrics']:
            continue
        config = config_for(s, m)
        cohort = digest([s['dataset'], s['purpose'], s['questions'], s['fake']])
        common = {k: v for k, v in config.items() if k not in
                  ('bank', 'manifest', 'protocol', 'rounds', 'method_hash', 'agents', 'version', 'agent_prompts')}
        known = all(config.get(k) is not None for k in ('model', 'code', 'scoring', 'temperature'))
        if s['context'] != 'closed_book' and not (config['retrieval'] or config.get('sources')):
            known = False
        group = digest([cohort, common, None if known else key])
        rows.append(dict(target=target, source=key, method=m, cohort=cohort, group=group, known=known,
                         rank=s['eligible'], config=config, best=[], **s['metrics'][m]))
    groups = defaultdict(list)
    for r in rows:
        if r['rank']:
            groups[r['group']].append(r)
    for peers in groups.values():
        for field in (*QUALITY, *COST):
            valid = [r for r in peers if covered(r, field)]
            if len(valid) >= 2:
                best = (min if field in COST else max)(r['values'][field] for r in valid)
                for r in valid:
                    if r['values'][field] == best:
                        r['best'].append(field)
    return dict(items=rows)


def covered(row, field):
    return (row['values'].get(field) is not None
            and row['coverage'].get(field) == row['config']['count'] * row['config']['repeats'])


def costs(store, query):
    rows = matrix(store, query)['items']
    x, y = query.cost, query.quality
    valid = [r for r in rows if r['rank'] and covered(r, x) and covered(r, y)]
    valid_ids = {r['target'] for r in valid}
    by_group = defaultdict(list)
    for r in valid:
        by_group[r['group']].append(r)
    result = []
    for r in rows:
        peers = by_group[r['group']]
        def dominates(p):
            a, b = p['values'], r['values']
            return a[x] <= b[x] and a[y] >= b[y] and (a[x] < b[x] or a[y] > b[y])
        usable = r['target'] in valid_ids
        better = [p['target'] for p in peers if dominates(p)] if usable else []
        affordable = [p['values'][y] for p in peers if query.budget is not None and p['values'][x] <= query.budget]
        result.append(dict(target=r['target'], eligible=usable, dominated_by=better,
                           frontier=usable and not better, recommended=bool(usable and affordable and
                           r['values'][x] <= query.budget and r['values'][y] == max(affordable))))
    return dict(items=result)
