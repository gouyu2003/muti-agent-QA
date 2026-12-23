"""Freeze, recheck and fail before the first request on isolated offline jobs."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from backend.research_bridge import Releases
from src.evaluation import compatibility as checks
from src.evaluation.experiment_config import METHODS, digest, read_json
from src.evaluation.platform_store import EvaluationFailure, EvaluationStore, JobRequest
from src.evaluation.platform_worker import execute
from src.runtime.service import RunService
from src.runtime.system_store import SystemStore
from test_platform_evaluation import fake_graph_phases, isolated, new_job, questions, published_custom_system
from test_subquestion_protocol import mocked_models, publish, workspace


def test_new_freeze_has_archive_and_a_separate_registry(monkeypatch, tmp_path):
    store = EvaluationStore()
    calls = fake_graph_phases(monkeypatch)
    bank = store.import_bank('Demo', '', questions(1))
    fields = JobRequest(name='Frozen', bank_id=bank['bank_id'], bank_version=1,
        targets=[dict(kind='builtin', method='debate')])
    token = store.preflight(fields, SystemStore())['token']
    job = store.create_job(fields.model_copy(update={'preflight_token': token}), SystemStore())
    key = job['job_id']
    directory = store.job_directory(key)
    initial = read_json(directory / 'conditions.json')
    assert initial['archive'] == checks.sha(directory / 'source.zip')
    assert 'src/runtime/debate_agent.py' in initial['core']['files']
    assert 'src/runtime/lead_agent.py' not in initial['core']['files']
    # A real, independent module in the copied tree, registered separately from defaults.
    shutil.copytree(checks.ROOT / 'src', tmp_path / 'src', ignore=shutil.ignore_patterns('__pycache__'))
    monkeypatch.setattr(checks, 'ROOT', tmp_path)
    module = tmp_path / 'src/runtime/independent.py'
    module.write_text('def run(): return 1\n')
    with pytest.raises(EvaluationFailure, match='未归类'):
        store.queue(key)
    registry = tmp_path / checks.REGISTRY
    entries = read_json(registry)
    entries['independent'] = ['src/runtime/independent.py']
    registry.write_text(json.dumps(entries))
    module.write_text('def run(): return 2\n')
    (tmp_path / 'src/runtime/lead_agent.py').write_text('def lead_decision(): return None\n')
    new_identity = dict(initial['identity'], source_sha256='a' * 64)
    monkeypatch.setattr('src.evaluation.platform_store.identity', lambda: new_identity)
    monkeypatch.setattr('src.evaluation.platform_worker.identity', lambda: new_identity)
    store.queue(key)
    execute(store, key, service_factory=RunService)
    assert calls and store.job(key)['progress']['completed'] == 1
    assert METHODS == ['single_rag', 'pipeline_fixed', 'pipeline_adaptive', 'multi_expert', 'lead', 'debate']
    assert read_json(directory / 'conditions.json') == initial
    assert read_json(directory / 'execution.json')['identity'] == initial['identity']
    events = [read_json(p) for p in (directory / 'admissions').glob('*.json')]
    assert any(e['phase'] == 'worker' and e['changes'] == ['source_sha256'] for e in events)
    assert any(not e['permitted'] for e in events)


@pytest.mark.parametrize('module, marker, addition', [
    ('protocols_v2.py', '    return results + [',
     "    results.append(dict(results[0], template_id='independent'))\n"),
    ('protocol_runtime.py', "    local = local_state(input_data['question'], input_data['reads'],",
     "    if stage.kind == 'independent':\n        return {}\n"),
])
def test_debate_shared_protocol_edits_require_review(monkeypatch, tmp_path, module, marker, addition):
    """The file-level guard also catches additions outside Debate's execution path."""
    store = EvaluationStore()
    key = new_job(store, methods=['debate'], records=questions(1))['job_id']
    calls = fake_graph_phases(monkeypatch)
    directory = store.job_directory(key)
    shutil.copytree(checks.ROOT / 'src', tmp_path / 'src', ignore=shutil.ignore_patterns('__pycache__'))
    monkeypatch.setattr(checks, 'ROOT', tmp_path)
    path = tmp_path / 'src/runtime' / module
    original = path.read_bytes()
    assert original.count(marker.encode()) == 1
    changed = original.replace(marker.encode(), (addition + marker).encode())
    compile(changed, str(path), 'exec')

    path.write_bytes(changed)
    with pytest.raises(EvaluationFailure, match=module):
        store.queue(key)
    path.write_bytes(original)
    store.queue(key)
    path.write_bytes(changed)
    with pytest.raises(EvaluationFailure, match=module):
        execute(store, key, service_factory=RunService)
    assert not calls and not (directory / 'tasks.sqlite3').exists()
    events = [read_json(p) for p in (directory / 'admissions').glob('*.json')]
    assert {'queue', 'worker'} <= {e['phase'] for e in events if not e['permitted']}


def test_change_after_queue_and_mixed_methods(monkeypatch):
    store = EvaluationStore()
    key = new_job(store, methods=['lead', 'debate'], records=questions(1))['job_id']
    directory = store.job_directory(key)
    calls = fake_graph_phases(monkeypatch)
    store.queue(key)
    real_sha = checks.sha
    for name in ('runtime/debate_agent.py', 'runtime/lead_agent.py', 'llm.py', 'knowledge/bm25_retriever.py',
                 'evaluation/experiment_scores.py', 'runtime/protocol_runtime.py', 'llm_usage.py'):
        with monkeypatch.context() as patch:
            patch.setattr(checks, 'sha', lambda p: 'changed' if p.as_posix().endswith('/' + name) else real_sha(p))
            with pytest.raises(EvaluationFailure, match='实验条件已变化'):
                execute(store, key, service_factory=RunService)
    assert not calls and not (directory / 'tasks.sqlite3').exists()
    job = store.frozen(key)[1]
    for part in ('records', 'definitions'):
        changed = deepcopy(job)
        changed[part] = {}
        with pytest.raises(EvaluationFailure, match='题单'):
            checks.admit_platform(directory, changed, 'worker', job['identity'])
    for part in ('templates', 'dependencies'):
        changed = deepcopy(job['identity'])
        changed[part][next(iter(changed[part]))] = 'different'
        with pytest.raises(EvaluationFailure, match=part):
            checks.admit_platform(directory, job, 'worker', changed)
    (directory / 'source.zip').write_bytes(b'damaged')
    with pytest.raises(EvaluationFailure, match='源码包'):
        execute(store, key, service_factory=RunService)
    assert not calls


def test_legacy_rules_never_fallback_and_unknown_remains_readable(monkeypatch):
    store = EvaluationStore()
    key = new_job(store, records=questions(1))['job_id']
    original = store.frozen(key)[1]
    def set_format(version):
        item = checks.platform_inputs(original)
        item['schema_version'] = version
        item['sha256'] = digest(item)
        with store.connection() as db:
            db.execute('UPDATE jobs SET document=? WHERE id=?', (json.dumps(item), key))
    set_format(99)
    assert store.job(key)['status'] == 'draft'
    with pytest.raises(EvaluationFailure, match='未知'):
        store.queue(key)
    set_format(2)
    with monkeypatch.context() as patch:
        patch.setattr('src.evaluation.platform_store.identity', lambda: dict(original['identity'], source_sha256='different'))
        with pytest.raises(EvaluationFailure, match='恢复原版'):
            store.queue(key)
    # Simulate an actual pre-migration draft, without a new format sidecar.
    folder = store.job_directory(key)
    backup = folder.with_name('new-format-fixture')
    backup.mkdir()
    for item in folder.iterdir():
        item.rename(backup / item.name)
    folder.rmdir()
    fake_graph_phases(monkeypatch)
    store.queue(key)
    execute(store, key, service_factory=RunService)
    assert store.job(key)['status'] == 'completed'
    assert 'compatibility' not in read_json(folder / 'execution.json')


def test_release_options_use_one_authenticated_request(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.research_bridge import install, release_options
    monkeypatch.setenv('MAQA_APP_PORT', '8000')
    monkeypatch.setenv('MAQA_SERVICE_TOKEN', 'test-only')
    app = FastAPI()
    install(app)
    systems, key = published_custom_system()
    app.state.system_store = systems
    calls = []
    with TestClient(app) as client:
        assert client.get('/internal/releases?availability=true').status_code == 403
        client.event_hooks['request'].append(lambda req: calls.append(req.url.path))
        bridge = Releases(client)
        result = release_options(bridge)
        assert calls == ['/internal/releases']
        assert result == release_options(systems)
        assert result[0]['system_id'] == key and result[0]['available']
        assert set(result[0]) == {'system_id', 'name', 'version', 'available', 'unavailable_reason'}
        assert bridge.run_snapshot(key, 'v1')['system_ref']['system_id'] == key


def test_list_only_reconciles_active_jobs(monkeypatch):
    from backend import evaluations_api as api
    from unittest.mock import Mock
    catalog = Mock()
    finished = dict(job_id='old', status='completed')
    catalog.jobs.return_value = [finished, dict(job_id='live', status='running')]
    catalog.job.return_value = dict(job_id='live', status='interrupted')
    monkeypatch.setattr(api, 'store', lambda: catalog)
    reconcile = Mock()
    monkeypatch.setattr(api, 'reconcile', reconcile)
    assert api.jobs()['items'] == [finished, catalog.job.return_value]
    catalog.jobs.assert_called_once_with(include_archived=False)
    reconcile.assert_called_once_with(catalog, 'live')
    catalog.job.assert_called_once_with('live')


def test_published_release_handoff_and_missing_material(monkeypatch):
    systems, key = published_custom_system()
    bridge = Releases(None)
    monkeypatch.setattr(bridge, 'fetch', lambda **args: systems.run_snapshot(args['system_id'], args['version']))
    store = EvaluationStore()
    bank = store.import_bank('Demo', '', questions(1, context=False))
    fields = JobRequest(name='Pinned', bank_id=bank['bank_id'], bank_version=1, context_mode='system_sources',
                        targets=[dict(kind='system', system_id=key, version='v1')])
    fields.preflight_token = store.preflight(fields, bridge)['token']
    job = store.create_job(fields, bridge)['job_id']
    updated = deepcopy(systems.get(key)['draft'])
    updated['name'] = 'Second release'
    systems.save(key, 1, updated)
    systems.publish(key, 2)
    with pytest.raises(EvaluationFailure, match='重新执行'):
        store.create_job(fields.model_copy(update={'targets': [fields.targets[0].model_copy(update={'version': 'v2'})]}), bridge)
    calls = fake_graph_phases(monkeypatch)
    store.queue(job)
    execute(store, job, service_factory=RunService)
    assert calls and store.job(job)['status'] == 'completed'
    snapshot = next(iter(store.frozen(job)[1]['definitions'].values()))['snapshot']
    assert snapshot['system_ref']['system_version'] == 'v1'
    Path(next(iter(snapshot['sources'].values()))['resolved_path']).unlink()
    with pytest.raises(EvaluationFailure, match='材料'):
        store.queue(job)


@pytest.mark.parametrize('conflict', [False, True])
def test_real_platform_subquestion_trace(workspace, monkeypatch, tmp_path, conflict):
    queries, assessments, messages = mocked_models(monkeypatch, mixed=conflict, persist_gap=not conflict)
    system, version = publish(workspace, 'subquestion_adaptive_lead')
    store = EvaluationStore(tmp_path / 'eval')
    bank = store.import_bank('Trace', '', questions(1))
    fields = JobRequest(name='Trace', bank_id=bank['bank_id'], bank_version=1,
        targets=[dict(kind='system', system_id=system['system_id'], version=version['version'])])
    fields.preflight_token = store.preflight(fields, workspace[1])['token']
    key = store.create_job(fields, workspace[1])['job_id']
    store.queue(key)
    execute(store, key, service_factory=RunService)
    assert store.job(key)['progress']['completed'] == 1
    assert len(assessments) == 2 and len(queries) == 2
    assert bool(messages) == conflict
    with sqlite3.connect(store.job_directory(key) / 'runs.sqlite3') as db:
        events = [json.loads(row[0]) for row in db.execute(
            "SELECT payload_json FROM trace_events WHERE event_type='route_decided' ORDER BY sequence")]
    assert any(e.get('target') == 'supplement' for e in events)
    assert any(e.get('target') == 'review' for e in events)
