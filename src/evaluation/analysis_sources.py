"""Read-only adapters for existing evaluation ledgers. Never bootstrap a database here."""
from collections import defaultdict
import json
import re

from . import mmlu_pro
from .platform_archives import get_archive
from .platform_review import readonly
from .platform_store import EvaluationFailure, EvaluationStore


class AnalysisStore(EvaluationStore):
    def __init__(self, root=None):
        self.root = self.resolve_root(root)

    def connection(self):
        return readonly(self.root / 'platform.sqlite3')


def require(condition, message):
    if not condition:
        raise EvaluationFailure(message, 409)


def method_key(source, method):
    return f'{source}:{method}'


def hot_info(key, doc, name=None):
    archive = key.startswith('archive_')
    if archive:
        config = doc['config']
        methods = {m: m for m in config['methods']}
        name = doc['source_key']
        records = doc['manifest']['samples']
        samples = [r['sample_id'] for r in records]
        dynamic = []
    else:
        config = doc['request']
        methods = {k: v['label'] for k, v in doc['definitions'].items()}
        records = doc['records']
        samples = [r['_id'] for r in records]
        dynamic = [k for k, v in doc['definitions'].items()
                   if ((v['snapshot'].get('protocol_plan') or {}).get('spec') or {}).get('family') == 'subquestion_adaptive']
    info = dict(id=key, kind='archive' if archive else 'job', name=name, methods=methods,
                groups=sorted({r.get('type') or 'unknown' for r in records}),
                purpose=config.get('purpose') or 'legacy', count=len(samples), dynamic=dynamic,
                model=(config.get('model') or {}).get('name'), top_k=config.get('top_k'),
                debate_rounds=config.get('debate_rounds'), repeats=doc.get('repeats', config.get('repeats', 1)))
    return info, samples


def sources(store):
    items = []
    if (store.root / 'platform.sqlite3').is_file():
        with store.connection() as db:
            for key, name, doc in db.execute("""SELECT j.id,j.name,j.document FROM jobs j
                    LEFT JOIN job_catalog c ON j.id=c.job_id
                    WHERE j.status='completed' AND coalesce(c.archived,0)=0 ORDER BY j.created_at DESC"""):
                items.append(hot_info(key, json.loads(doc), name)[0])
            for key, doc in db.execute('SELECT id,document FROM cli_archives ORDER BY created_at DESC'):
                items.append(hot_info(key, json.loads(doc))[0])
    path = store.root / 'mmlu-pro/jobs.sqlite3'
    if path.is_file():
        with readonly(path) as db:
            for key, name, profile in db.execute("SELECT id,name,profile FROM jobs WHERE state='completed' ORDER BY rowid DESC"):
                p = json.loads(profile)
                items.append(dict(id=key, name=name, kind='mmlu', selection=p['selection'], fake=p['fake'],
                                  count=len(p['manifest']['records']), methods={m: m.title() for m in p['methods']},
                                  groups=sorted({r['category'] for r in p['manifest']['records']}),
                                  model=p['model']['model'], purpose=p['manifest']['purpose'], dynamic=[], repeats=1))
    return items


def hot_rows(store, key, methods, repeat):
    require(re.fullmatch(r'(eval|archive)_[0-9a-f]{32}', key), '实验来源标识无效。')
    if key.startswith('archive_'):
        doc = get_archive(store, key)
        info, samples = hot_info(key, doc)
        with store.connection() as db:
            rows = [json.loads(r[0]) for r in db.execute("""SELECT document FROM cli_results
                    WHERE archive_id=? AND json_extract(document,'$.attempt')=1
                    AND json_extract(document,'$.repeat')=?""", (key, repeat))]
    else:
        job, frozen = store.frozen(key)
        require(job['status'] == 'completed', '请选择已完成的任务。')
        info, samples = hot_info(key, frozen, job['name'])
        path = store.job_directory(key) / 'tasks.sqlite3'
        require(path.is_file(), '缺少任务账本。')
        rows = []
        with readonly(path) as db:
            for row in db.execute("""SELECT t.sample_id,t.method_id,a.run_id,a.status,a.result_json
                    FROM tasks t JOIN attempts a USING(task_id) WHERE a.attempt=1 AND t.repeat=?""", (repeat,)):
                if row['method_id'] not in methods:
                    continue
                require(row['result_json'], '首次作答尚无结果。')
                result = json.loads(row['result_json'])
                require(all(result[k] == row[k] for k in ('sample_id', 'method_id', 'run_id', 'status')),
                        '任务账本与逐题结果不一致。')
                rows.append(result)
    require(repeat < info['repeats'], '所选重复轮次不存在。')
    require(samples and len(set(samples)) == len(samples), '冻结题单为空或含重复题号。')
    require(set(methods) <= info['methods'].keys(), '所选方法不属于该实验。')
    columns = {m: {} for m in methods}
    for r in rows:
        m, qid = r['method_id'], r['sample_id']
        if m not in columns:
            continue
        require(qid not in columns[m], f'{qid} 存在重复首次作答。')
        require(r['status'] in ('completed', 'failed'), f'{qid} 没有可计分的终态。')
        gold = r.get('gold') or {}
        require(gold.get('answer') is not None and (r.get('question') or '').strip() and r.get('type')
                and isinstance(gold.get('supporting_facts'), list), f'{qid} 缺少题面、题型、标准答案或支持句。')
        scores = r.get('scores') or {}
        if r['status'] == 'failed':
            scores = dict(em=0, f1=0, sp_f1=0, joint_f1=0)
        require(scores.get('em') in (0, 1), f'{qid} 缺少有效 EM 评分。')
        require(all(isinstance(scores.get(k), (int, float)) and 0 <= scores[k] <= 1
                    for k in ('f1', 'sp_f1', 'joint_f1')), f'{qid} 缺少完整 F1 评分。')
        metrics = r.get('metrics') or {}
        columns[m][qid] = dict(id=qid, question=r['question'].strip(), group=r.get('type') or 'unknown',
                               gold=gold['answer'], facts=sorted(gold.get('supporting_facts') or []),
                               run_id=r['run_id'], answer=r.get('answer'), status=r['status'], scores=scores,
                               calls=metrics.get('llm_call_count'), tokens=metrics.get('total_tokens'),
                               duration=metrics.get('duration_ms'))
    for method, column in columns.items():
        require(column.keys() == set(samples), f'{method} 的首次作答与冻结题单不一致，请检查缺失记录。')
    return info, columns


def mmlu_rows(store, key):
    require(re.fullmatch(r'mmlu_[0-9a-f]{32}', key), 'MMLU-Pro 来源标识无效。')
    path = store.root / 'mmlu-pro/jobs.sqlite3'
    require(path.is_file(), '尚无 MMLU-Pro 数据。')
    with readonly(path) as db:
        job, profile = mmlu_pro._job(db, key)
        require(job['state'] == 'completed', '请选择已完成的 MMLU-Pro 任务。')
        manifest = profile['manifest']
        records = {r['question_id']: r for r in manifest['records']}
        require(records and len(records) == len(manifest['records']), 'MMLU-Pro 题单为空或含重复题号。')
        calls = defaultdict(list)
        for qid, method, state, raw in db.execute('SELECT qid,method,state,response FROM calls WHERE job_id=?', (key,)):
            if state == 'completed':
                usage = (json.loads(raw) if raw else {}).get('usage') or {}
                tokens = (usage['prompt_tokens'] + usage['completion_tokens']
                          if all(usage.get(k) is not None for k in ('prompt_tokens', 'completion_tokens')) else None)
                calls[qid, method].append(tokens)
        superseded = {(q, m): count for q, m, count in db.execute(
            'SELECT qid,method,count(*) FROM superseded_calls WHERE job_id=? GROUP BY qid,method', (key,))}
        columns = {m: {} for m in profile['methods']}
        for qid, method, state, raw in db.execute('SELECT qid,method,state,result FROM tasks WHERE job_id=?', (key,)):
            require(state == 'completed' and raw and qid in records, f'{qid} 缺少有效 MMLU-Pro 作答。')
            require(str(qid) not in columns[method], f'{qid} 出现重复的 MMLU-Pro 作答。')
            record = records[qid]
            result = json.loads(raw)
            rounds = result['scores']
            require(rounds and rounds[-1].get('correct') in (0, 1), f'{qid} 缺少末轮固定评分。')
            totals = calls[qid, method]
            words = sum(len(text.split()) for text in [record['question'], *record['options']] if text)
            columns[method][str(qid)] = dict(
                id=str(qid), group=record['category'], words=words, question=mmlu_pro.question_text(record),
                gold=record['answer'], answer=rounds[-1].get('prediction'), rounds=rounds, status=state,
                scores={'em': rounds[-1]['correct']}, duration=result.get('duration_ms'), calls=len(totals),
                tokens=sum(totals) if totals and None not in totals else None, superseded=superseded.get((qid, method), 0))
        expected = set(map(str, records))
        require(columns and all(col.keys() == expected for col in columns.values()), 'MMLU-Pro 对照中有方法缺少题目。')
        return columns
