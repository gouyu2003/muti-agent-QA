"""Offline API coverage for the research workbench."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from backend.evaluations_api import router
from src.evaluation.experiment_config import digest
from src.evaluation.platform_store import EvaluationFailure, EvaluationStore
from src.evaluation.research_notes import Note, resolve

BASE = '/api/v1/evaluations'
A, B, C = ['eval_' + str(n)*32 for n in (1, 2, 3)]


def build(store, key, model, ids):
    records = [dict(_id=q, question='Q ' + q, type='bridge', answer='a', supporting_facts=[['t', 1]]) for q in ids]
    methods = ['single_rag', 'lead', 'debate']
    doc = dict(bank=dict(name='test'), records=records, repeats=1, identity=dict(source_sha256='same'),
               request=dict(purpose='development', model=dict(name=model, temperature=0), retrieval_mode='bm25'),
               definitions={m: dict(label=m, snapshot={}) for m in methods})
    with store.connection() as db:
        db.execute("INSERT INTO jobs VALUES (?, 'test','completed',?,'','',NULL)",
                   (key, json.dumps(dict(doc, sha256=digest(doc)))))
    folder = store.job_directory(key)
    folder.mkdir(parents=True)
    report = dict(complete=True, methods={})
    with sqlite3.connect(folder / 'tasks.sqlite3') as db:
        db.executescript('CREATE TABLE tasks(task_id,repeat); CREATE TABLE attempts(task_id,attempt,status,result_json);')
        for i, m in enumerate(methods):
            report['methods'][m] = dict(statuses={}, scores={'em': dict(value=1, scored=len(ids))},
                usage=dict(total_tokens=dict(mean_reported=[100, 120, 20][i], reported=len(ids)-int(i==2))))
            for q in records:
                task = m + q['_id']
                db.execute('INSERT INTO tasks VALUES (?,0)', (task,))
                r = dict(sample_id=q['_id'], method_id=m, question=q['question'], gold=dict(answer='a'),
                         scores=dict(em=1), status='completed', run_id=task, labels=['invalid_schema','request_retry_recovered'])
                db.execute("INSERT INTO attempts VALUES (?,1,'completed',?)", (task, json.dumps(r)))
                db.execute("INSERT INTO attempts VALUES (?,2,'failed',?)",
                           (task, json.dumps(dict(r, status='failed', run_id=task+'2', labels=['answer_mismatch']))))
    (folder/'summary.json').write_text(json.dumps(report))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_EVALUATIONS_DIR', str(tmp_path))
    store = EvaluationStore()
    build(store, A, 'v1', ['1','2'])
    build(store, B, 'v2', ['2','1'])
    build(store, C, 'v1', ['1','3'])
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(EvaluationFailure)
    async def failure(_, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status)
    return TestClient(app)


def test_groups_and_cost_coverage(client):
    assert len(client.get(BASE + '/overview/sources').json()['items']) == 3
    history = client.get(BASE + '/overview/history', params={'ids': A+','+B,'offset':1,'limit':1}).json()
    assert history['total'] == 2 and history['items'][0]['id'] == B
    targets = [A+':single_rag', A+':lead', A+':debate', B+':lead', C+':lead']
    rows = client.post(BASE+'/overview/matrix', json=dict(targets=targets)).json()['items']
    assert rows[0]['cohort'] == rows[3]['cohort'] != rows[4]['cohort']
    assert rows[0]['group'] != rows[3]['group']
    assert rows[0]['best'] == ['em','tokens'] and rows[1]['best'] == ['em'] and not rows[3]['best']
    costs = client.post(BASE+'/overview/costs', json=dict(targets=targets, cost='tokens',quality='em',budget=105)).json()['items']
    assert costs[0]['recommended'] and costs[0]['frontier']
    assert costs[1]['dominated_by'] == targets[:1]
    assert not costs[2]['eligible'] and not costs[2]['recommended'] and not costs[3]['recommended']
    diff = client.post(BASE+'/overview/config-diff',json=dict(targets=targets[2:4])).json()['items']
    assert next(r for r in diff if r['field']=='model')['different']
    assert client.post(BASE+'/overview/pairs',json=dict(targets=targets[-2:])).status_code == 409
    assert client.post(BASE+'/overview/pairs',json=dict(targets=targets[:2])).json()['counts']=={'both':2}


def test_diagnostics_and_retries(client):
    path = BASE+'/overview/diagnostics'
    q = dict(source=A,method='lead')
    r = client.post(path, json=dict(q,label='invalid_schema',limit=1,offset=1)).json()
    assert r['count']==r['completed']==r['total']==2 and r['counts']['request_retry_recovered']==2
    assert len(r['items'])==1 and r['items'][0]['qid']=='2'
    retry = client.post(path,json=dict(q,view='retry')).json()
    assert retry['failed']==2 and 'answer_mismatch' not in retry['counts']
    assert client.post(path,json=dict(q,run='debate1')).json()['total']==0


def test_notes_and_transfer(client,tmp_path):
    path = BASE+'/research/'
    db = tmp_path/'platform.sqlite3'
    before = db.read_bytes()
    ref = dict(source=A,method='lead',qid='1',run='lead1')
    case = dict(refs=[ref, dict(ref,source=B,method='debate',run='debate1')], note='test')
    assert client.put(path+'annotations',json=dict(items=[case,dict(refs=[dict(source=A)],tags=['dev'])])).json()['added']==2
    data = client.get(path+'export').json()
    assert 'question' not in str(data) and 'linked' not in str(data)
    data['items'][0]['refs'][0]['source']='eval_'+'9'*32
    data['items'][0]['note']='new'
    counts=client.post(path+'import',json=dict(data=data)).json()
    assert counts['conflict']==counts['duplicate']==1
    assert client.get(path+'annotations').json()['items'][0]['note']=='test'
    client.post(path+'import',json=dict(data=data,preview=False,overwrite=True))
    saved = client.get(path+'annotations').json()['items'][0]
    assert saved['note']=='new' and saved['linked']
    assert client.delete(path+'annotations/'+saved['id']).status_code==200
    assert len(client.get(path+'annotations').json()['items'])==1
    assert db.read_bytes()==before
    assert client.put(path+'annotations',json=dict(items=[dict(refs=[dict(ref,run='wrong')])])).status_code==409
    file = tmp_path/'research/annotations.json'
    file.write_text('broken')
    assert client.put(path+'annotations',json=dict(items=[])).status_code==409 and file.read_text()=='broken'


def test_unmatched_or_ambiguous_references():
    old = Note(refs=[dict(source=A,fingerprint='x')])
    assert not resolve(old,{})[1]
    items={key:dict(id=key,fingerprint='x') for key in (B,C)}
    assert not resolve(old,items)[1]
    assert resolve(old,{B:items[B]})[0].refs[0].source==B


def test_corrupt_source_isolated_and_concurrent_notes(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_EVALUATIONS_DIR', str(tmp_path))
    store = EvaluationStore()
    build(store, A, 'v1', ['1', '2'])
    build(store, B, 'v2', ['2', '1'])
    bad = 'eval_' + 'd' * 32
    with store.connection() as db:
        db.execute("INSERT INTO jobs VALUES (?, 'broken','completed','{not-json','','',NULL)", (bad,))
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(EvaluationFailure)
    async def failure(_, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status)
    client = TestClient(app)

    cat = client.get(BASE + '/overview/sources').json()
    assert len(cat['items']) == 2
    assert any(bad in w for w in cat['warnings'])

    def save(idx):
        return client.put(BASE + '/research/annotations',
                          json=dict(items=[dict(refs=[dict(source=A, method='lead', qid='1', run='lead1') if idx == 0 else dict(source=A if idx % 2 else B)],
                                                note=f'n-{idx}')]))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(save, range(6)))
    assert all(r.status_code == 200 for r in results)
    saved = client.get(BASE + '/research/annotations').json()['items']
    assert len(saved) == 3
    assert {item['note'] for item in saved} & {'n-0'}

