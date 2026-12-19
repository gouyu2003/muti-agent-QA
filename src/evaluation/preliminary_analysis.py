"""Paired, first-attempt comparisons and subquestion transitions for saved experiments."""
from collections import Counter, defaultdict
import json
from statistics import fmean
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .analysis_sources import hot_rows, method_key, mmlu_rows, require
from .platform_review import readonly


class Comparison(BaseModel):
    model_config = ConfigDict(extra='forbid')
    targets: list[str] = Field(min_length=2, max_length=32)
    repeat: int = Field(default=0, ge=0)
    group: str = ''
    length: Literal['', 'short', 'long'] = ''
    search: str = Field(default='', max_length=200)


class Questions(Comparison):
    outcome: Literal['', 'both', 'left', 'right', 'neither'] = ''
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


def summarize(rows):
    def average(values):
        known = [x for x in values if x is not None]
        return fmean(known) if known else None

    scores = {k: average(r['scores'].get(k) for r in rows) for k in ('em', 'f1', 'sp_f1', 'joint_f1')}
    return dict(count=len(rows), correct=sum(r['scores']['em'] == 1 for r in rows),
                failed=sum(r['status'] == 'failed' for r in rows), **scores,
                calls=average(r['calls'] for r in rows), tokens=average(r['tokens'] for r in rows),
                token_count=sum(r['tokens'] is not None for r in rows),
                duration=average(r['duration'] for r in rows),
                valid_calls=sum(r['calls'] or 0 for r in rows),
                superseded=sum(r.get('superseded', 0) for r in rows))


def domain(store, key):
    columns = mmlu_rows(store, key)
    groups = sorted({r['group'] for r in next(iter(columns.values())).values()})
    return dict(groups=groups, overall={m: summarize(list(col.values())) for m, col in columns.items()},
                subjects={g: {m: summarize([r for r in col.values() if r['group'] == g])
                              for m, col in columns.items()} for g in groups})


def aligned(store, query):
    require(len(set(query.targets)) == len(query.targets), '请选择不同的对比对象。')
    selections = defaultdict(list)
    for target in query.targets:
        key, _, method = target.partition(':')
        require(method, '请指定来源和方法。')
        selections[key].append(method)
    columns = {}
    purposes = set()
    mmlu = any(k.startswith('mmlu_') for k in selections)
    if mmlu:
        require(len(selections) == 1 and not query.repeat, '请选择同一 MMLU-Pro 作业的两种方法。')
    for key, methods in selections.items():
        if mmlu:
            rows = mmlu_rows(store, key)
            require(set(methods) <= rows.keys(), '该作业没有选中的方法。')
        else:
            info, rows = hot_rows(store, key, methods, query.repeat)
            purposes.add(info['purpose'])
            require(len(purposes) == 1, '不能混用开发集、正式评价集或其他用途的任务。')
        for method in methods:
            columns[method_key(key, method)] = rows[method]

    base = columns[query.targets[0]]
    for name, col in columns.items():
        require(col.keys() == base.keys(), f'{name} 题号集合不一致，无法进行同题对比。')
        for k, r in col.items():
            require(all(r.get(field) == base[k].get(field) for field in ('question', 'gold', 'facts', 'group')),
                    f'题号 {k} 的题面、标准答案、支持句或题型不一致。')
    return columns, mmlu


def lengths(base, mmlu):
    groups = defaultdict(list)
    for k, r in base.items():
        if mmlu or r['group'] == 'bridge':
            groups[r['group']].append(k)
    result = {}
    for keys in groups.values():
        keys.sort(key=lambda k: (base[k]['words'], int(k)) if mmlu else (len(base[k]['question'].split()), k))
        for i, k in enumerate(keys):
            result[k] = 'short' if i < len(keys) // 2 else 'long'
    return result


def compare(store, query):
    columns, mmlu = aligned(store, query)
    left, right = (columns[k] for k in query.targets[:2])
    sizes = lengths(left, mmlu)
    pairs = []
    groups = sorted({r['group'] for r in left.values()})
    for k, row in left.items():
        if query.group and query.group != row['group'] or query.length and sizes.get(k) != query.length:
            continue
        if query.search.strip().lower() not in k.lower():
            continue
        a, b = row['scores']['em'], right[k]['scores']['em']
        outcome = ('both' if b else 'left') if a else ('right' if b else 'neither')
        pairs.append((k, outcome))
    if isinstance(query, Questions):
        selected = [(k, o) for k, o in pairs if not query.outcome or o == query.outcome]
        selected.sort(key=lambda item: int(item[0]) if mmlu else item[0])
        items = [dict(id=k, group=left[k]['group'], length=sizes.get(k), question=left[k]['question'],
                      gold=left[k]['gold'], outcome=o, sides=[side[k] for side in (left, right)])
                 for k, o in selected[query.offset:query.offset + query.limit]]
        return dict(total=len(selected), items=items)

    counts = defaultdict(Counter)
    for k, outcome in pairs:
        counts[left[k]['group']][outcome] += 1
    return dict(groups=groups, counts=counts, total=len(pairs), outcomes=Counter(o for _, o in pairs),
                metrics={name: summarize([col[k] for k, _ in pairs]) for name, col in columns.items()})


def route_summary(rows, events):
    transitions, first, last = Counter(), Counter(), Counter()
    paths = defaultdict(list)
    items = []
    retained = 0
    for row in rows:
        steps = events.get(row['run_id'], [])
        if not steps:
            require(row['status'] == 'failed', f"{row['id']} 缺少子问题分流轨迹。")
            paths['failed'].append(row)
            items.append(dict(**row, paths=['failed'], routes=[]))
            continue
        states = []
        for step in steps:
            routes = step['subquestion_routes']
            index = {r['sq_id']: r for r in routes}
            require(len(index) == len(routes) and (not states or index.keys() == states[0].keys()),
                    f"{row['id']} 的子问题编号重复或轮次间不一致。")
            states.append(index)
        supplement = any(s['reason'] == 'subquestions_missing' for s in steps)
        debate = any(s['reason'] == 'subquestions_conflict' for s in steps)
        tags = []
        if debate:
            tags.append('debate')
        if supplement:
            tags.append('supplement')
        if steps[0]['target'] == 'review':
            tags.append('direct')
        if row['status'] == 'failed':
            tags.append('failed')
        improved = False
        routes = []
        for sq, start in states[0].items():
            end = states[-1][sq]
            before, after = start['status'], end['status']
            first[before] += 1
            last[after] += 1
            transitions[before, after] += 1
            kept = supplement and len(states) > 1 and all(
                s[sq]['status'] == 'supported' and s[sq]['next_action'] == 'preserve' for s in states)
            retained += int(kept)
            improved |= start['next_action'] == 'supplement' and after == 'supported'
            routes.append(dict(id=sq, before=before, after=after, retained=kept,
                               steps=[s[sq] for s in states]))
        if supplement and row['status'] == 'completed':
            require(len(states) > 1, f"{row['id']} 缺少补检后诊断。")
            tags.append('improved' if improved else 'unchanged')
        for tag in tags:
            paths[tag].append(row)
        items.append(dict(**row, paths=tags, routes=routes))
    return dict(count=len(items), total=sum(first.values()), retained=retained, first=first, last=last,
                transitions=[dict(before=a, after=b, count=n, ratio=n / first[a])
                             for (a, b), n in sorted(transitions.items())],
                paths={k: summarize(v) for k, v in paths.items()}, items=items)


def subquestions(store, job_id, method, repeat):
    info, cols = hot_rows(store, job_id, [method], repeat)
    require(info['kind'] == 'job' and method in info['dynamic'], '请选择子问题动态协作任务。')
    rows = list(cols[method].values())
    run_ids = {r['run_id'] for r in rows}
    require(len(run_ids) == len(rows), '运行编号重复，无法关联轨迹。')
    path = store.job_directory(job_id) / 'runs.sqlite3'
    require(path.is_file(), '缺少原始运行轨迹库。')
    events = defaultdict(list)
    with readonly(path) as db:
        for run_id, payload in db.execute("""SELECT run_id,payload_json FROM trace_events
                WHERE event_type='route_decided' ORDER BY run_id,sequence"""):
            if run_id in run_ids:
                event = json.loads(payload)
                if event.get('subquestion_routes'):
                    events[run_id].append(event)
    return route_summary(rows, events)
