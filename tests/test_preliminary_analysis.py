"""Synthetic, offline coverage of the analysis endpoints. No experiment execution."""
from collections import defaultdict
import json
import sqlite3

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from backend.evaluations_api import router
from src.evaluation import preliminary_analysis as analysis
from src.evaluation.experiment_config import digest
from src.evaluation.platform_store import EvaluationFailure, EvaluationStore

BASE = '/api/v1/evaluations/analysis'
JOB = 'eval_' + '1' * 32
ARCHIVE = 'archive_' + '2' * 32
MMLU = 'mmlu_' + '3' * 32


def row(q, m, correct=1):
    return dict(sample_id=q, method_id=m, question=' Question ' + q, type='bridge', run_id=m + q,
                gold=dict(answer='a', supporting_facts=[['title', 0]]), status='completed',
                answer='a' if correct else 'b', scores=dict(em=correct, f1=correct, sp_f1=1, joint_f1=correct),
                metrics=dict(llm_call_count=2, duration_ms=2000, total_tokens=33))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_EVALUATIONS_DIR', str(tmp_path))
    store = EvaluationStore()
    ids = ['q2', 'q1']
    spec = dict(protocol_plan=dict(spec=dict(family='subquestion_adaptive')))
    frozen = dict(records=[dict(_id=q) for q in ids], request=dict(purpose='development'),
                  definitions=dict(dynamic=dict(label='Dynamic', snapshot=spec)), repeats=1)
    archive = dict(config=dict(methods=['single_rag'], purpose='development'), source_key='baseline-dev-001',
                   manifest=dict(samples=[dict(sample_id=q) for q in ids]))
    with store.connection() as db:
        db.execute("INSERT INTO jobs VALUES (?, 'test','completed',?,'','',NULL)",
                   (JOB, json.dumps(dict(frozen, sha256=digest(frozen)))))
        db.execute('INSERT INTO cli_archives VALUES (?,?,?)',
                   (ARCHIVE, json.dumps(dict(archive, sha256=digest(archive))), 'now'))
        for n, q in enumerate(ids):
            r = dict(row(q, 'single_rag'), repeat=0, attempt=1)
            if n:
                r.update(status='failed', scores=None, metrics={})
            db.execute('INSERT INTO cli_results VALUES (?,?,?)', (ARCHIVE, n, json.dumps(r)))
    directory = tmp_path / 'jobs' / JOB
    directory.mkdir(parents=True)
    with sqlite3.connect(directory / 'tasks.sqlite3') as db:
        db.executescript('CREATE TABLE tasks(task_id,sample_id,method_id,repeat);'
                         'CREATE TABLE attempts(task_id,attempt,run_id,status,result_json);')
        for q in ids:
            r = row(q, 'dynamic')
            r['question'] = r['question'].strip()
            db.execute("INSERT INTO tasks VALUES (?,?,'dynamic',0)", (q, q))
            for attempt in (1, 2):
                db.execute("INSERT INTO attempts VALUES (?,?,?,'completed',?)",
                           (q, attempt, r['run_id'], json.dumps(r) if attempt == 1 else None))
    with sqlite3.connect(directory / 'runs.sqlite3') as db:
        db.execute('CREATE TABLE trace_events(run_id,sequence,event_type,payload_json)')
        for q in ids:
            for n, e in enumerate(steps() if q == 'q1' else steps()[-1:]):
                db.execute("INSERT INTO trace_events VALUES (?,?,'route_decided',?)", ('dynamic' + q, n, json.dumps(e)))
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(EvaluationFailure)
    async def handle(_, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status)
    return TestClient(app)


def steps():
    return [dict(target=target, reason=reason, subquestion_routes=[
        dict(sq_id='a', status='supported', next_action='preserve'),
        dict(sq_id='b', status=status, next_action=action)])
        for target, reason, status, action in [('supplement', 'subquestions_missing', 'missing', 'supplement'),
                                                ('review', 'fallback', 'supported', 'preserve')]]


def test_first_attempt_pair_filter_trace_and_coverage(client, tmp_path):
    assert len(client.get(BASE + '/sources').json()['items']) == 2
    body = dict(targets=[ARCHIVE + ':single_rag', JOB + ':dynamic'])
    snapshot = (tmp_path / 'platform.sqlite3').read_bytes()
    result = client.post(BASE + '/compare', json=body).json()
    assert result['outcomes'] == {'both': 1, 'right': 1}
    metric = result['metrics'][body['targets'][0]]
    assert (metric['em'], metric['tokens'], metric['token_count'], metric['failed']) == (.5, 33, 1, 1)
    page = client.post(BASE + '/questions', json=dict(body, length='short', outcome='right')).json()
    assert page['total'] == 1 and page['items'][0]['id'] == 'q1'
    assert page['items'][0]['sides'][1]['run_id'] == 'dynamicq1'
    routes = client.get(BASE + '/subquestions/' + JOB + '?method=dynamic').json()
    assert routes['total'] == 4 and routes['retained'] == 1
    assert routes['paths']['improved']['count'] == routes['paths']['direct']['count'] == 1
    assert (tmp_path / 'platform.sqlite3').read_bytes() == snapshot


@pytest.mark.parametrize('change', ['duplicate', 'missing', 'gold', 'question', 'type', 'facts', 'pending'])
def test_reject_incompatible_pairs_before_filtering(client, tmp_path, change):
    with sqlite3.connect(tmp_path / 'platform.sqlite3') as db:
        r = json.loads(db.execute('SELECT document FROM cli_results WHERE position=0').fetchone()[0])
        if change == 'duplicate':
            db.execute('INSERT INTO cli_results VALUES (?,3,?)', (ARCHIVE, json.dumps(r)))
        elif change == 'missing':
            db.execute('DELETE FROM cli_results WHERE position=0')
        else:
            if change == 'gold':
                r['gold']['answer'] = 'different'
            elif change == 'facts':
                r['gold']['supporting_facts'] = [['other', 1]]
            elif change == 'pending':
                r['status'] = 'pending'
            else:
                r[change] = 'different'
            db.execute('UPDATE cli_results SET document=? WHERE position=0', (json.dumps(r),))
    res = client.post(BASE + '/compare', json=dict(targets=[ARCHIVE + ':single_rag', JOB + ':dynamic'], search='q1'))
    assert res.status_code == 409


def test_same_ids_do_not_override_split_boundary(client, tmp_path):
    with sqlite3.connect(tmp_path / 'platform.sqlite3') as db:
        archive = json.loads(db.execute('SELECT document FROM cli_archives').fetchone()[0])
        archive.pop('sha256')
        archive['config']['purpose'] = 'evaluation'
        db.execute('UPDATE cli_archives SET document=?', (json.dumps(dict(archive, sha256=digest(archive))),))
    result = client.post(BASE + '/compare', json=dict(targets=[ARCHIVE + ':single_rag', JOB + ':dynamic']))
    assert result.status_code == 409 and '不能混用' in result.json()['detail']


def test_length_partition_uses_numeric_mmlu_ties_and_lexical_bridge_ties():
    records = {k: dict(words=1, group='law') for k in ['10', '2', '3']}
    assert analysis.lengths(records, True) == {'2': 'short', '3': 'long', '10': 'long'}
    records = {k: dict(question='same length', group='bridge') for k in records}
    assert analysis.lengths(records, False) == {'10': 'short', '2': 'long', '3': 'long'}


def test_mmlu_final_round_and_superseded_costs(client, tmp_path):
    path = tmp_path / 'mmlu-pro'
    path.mkdir()
    record = dict(question_id=1, category='law', question='Which?', options=['A', 'B'], answer='A')
    profile = dict(manifest=dict(records=[record]), methods=['debate', 'single'])
    with sqlite3.connect(path / 'jobs.sqlite3') as db:
        db.executescript('CREATE TABLE jobs(id,state,profile); CREATE TABLE tasks(job_id,qid,method,state,result);'
                         'CREATE TABLE calls(job_id,qid,method,state,response); CREATE TABLE superseded_calls(job_id,qid,method);')
        db.execute("INSERT INTO jobs VALUES (?,'completed',?)", (MMLU, json.dumps(profile)))
        db.execute("INSERT INTO superseded_calls VALUES (?,1,'debate')", (MMLU,))
        for m in profile['methods']:
            db.execute("INSERT INTO tasks VALUES (?,1,?,'completed',?)",
                       (MMLU, m, json.dumps(dict(scores=[dict(correct=0), dict(correct=int(m == 'debate'))]))))
            db.execute("INSERT INTO calls VALUES (?,1,?,'completed',?)",
                       (MMLU, m, json.dumps(dict(usage=dict(prompt_tokens=5, completion_tokens=2)))))
    stat = client.get(BASE + '/domain?job_id=' + MMLU).json()['subjects']['law']['debate']
    assert stat['em'] == 1 and stat['valid_calls'] == stat['superseded'] == 1 and stat['tokens'] == 7
    res = client.post(BASE + '/compare', json=dict(targets=[MMLU + ':single', MMLU + ':debate']))
    assert res.json()['outcomes'] == {'right': 1}


def test_route_repeated_diagnosis_counts_subquestions_once():
    r = dict(run_id='r', id='a', calls=3, tokens=None, scores=dict(em=1), duration=0, status='completed')
    first, last = steps()
    summary = analysis.route_summary([r], {'r': [first, first, last]})
    assert summary['total'] == 2 and summary['retained'] == 1
    with pytest.raises(EvaluationFailure):
        analysis.route_summary([r], defaultdict(list))
    first.update(reason='subquestions_conflict', target='propose')
    first['subquestion_routes'][1].update(status='conflict', next_action='debate')
    conflict = analysis.route_summary([r], {'r': [first]})
    assert conflict['paths']['debate']['count'] == 1 and 'direct' not in conflict['paths']
