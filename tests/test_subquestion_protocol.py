"""Offline regressions for the publishable subquestion experiment."""

from copy import deepcopy
import json
import re
from types import SimpleNamespace

import pytest

from backend.systems_api import DraftFields
from src.evaluation.platform_store import EvaluationStore, JobRequest
from src.evaluation.platform_worker import execute as execute_job
from src.runtime.protocols import parse_protocol, protocol_templates
from src.runtime.service import RunService
from test_protocol_runtime import execute, instance, workspace


def publish(workspace, variant):
    spec = next(t['spec'] for t in protocol_templates() if t['template_id'] == variant)
    doc = workspace[0].save(dict(name=variant, spec=spec))
    release = workspace[0].publish(doc['protocol_id'], 1)
    bindings, agents = {}, []
    for slot, contract in spec['slots'].items():
        bindings[slot] = [f'{slot}_{i}' for i in range(contract['minimum'])]
        for key in bindings[slot]:
            value = instance(contract['role'], key)
            if contract['role'] == 'expert':
                value['source_id'] = None
            agents.append(value)
    fields = DraftFields.model_validate(dict(name=variant, agents=agents, protocol_bindings=bindings,
        protocol_ref=dict(protocol_id=release['protocol_id'], version=release['version'])))
    item = workspace[1].create(fields.model_dump(by_alias=True))
    assert not item['draft']['snapshot']['configuration_errors']
    published = workspace[1].publish(item['system_id'], 1)
    return item, published


def mocked_models(monkeypatch, mixed=False, persist_gap=False):
    planned = [dict(id=f'sq_{i}', question=f'Fact {i}?', keywords=[], depends_on=[]) for i in range(1, 5)]
    monkeypatch.setattr('src.runtime.protocol_runtime.planner_fn', lambda *_a, **_kw: {'sub_questions': planned})
    queries = []
    assessments = []
    messages = []

    def retrieve(local, **kwargs):
        queries.append([(q['id'], q['question']) for q in local['sub_questions']])
        groups = []
        for q in local['sub_questions']:
            key = q['id']
            count = 2 if key in ('sq_3', 'sq_4') else 1
            if key == 'sq_2' and (persist_gap or (mixed and len(queries) == 1)):
                count = 0
            chunks = [dict(text=f'{key} passage {i}', source_title=key, source_paragraph=i) for i in range(count)]
            groups.append(dict(sq_id=key, chunks=chunks, sufficiency='unknown'))
        return {'evidence_chunks': groups}

    monkeypatch.setattr('src.runtime.protocol_runtime.retriever_fn', retrieve)

    class Chat:
        def invoke(self, prompt, **kwargs):
            if '\n{"stage":' in prompt:
                request = json.loads(prompt[prompt.index('\n{"stage":') + 1:])
                stage = request['stage']
            else:
                request, stage = None, None
            if stage == 'diagnose':
                assessments.append(request)
                groups = {g['sq_id']: g['chunks'] for g in request['evidence']}
                result = {'assessments': []}
                for q in request['unresolved_sub_questions']:
                    key = q['id']
                    state = 'supported'
                    if key == 'sq_2' and not groups[key]:
                        state = 'missing'
                    elif mixed and key in ('sq_3', 'sq_4'):
                        state = 'conflict'
                    result['assessments'].append(dict(sq_id=key, status=state, answer='Known' if state=='supported' else '',
                        query='Lookup Amber institute opening year' if state=='missing' else '', reason=f'Assess {key}',
                        references=[dict(sq_id=key, evidence_id=e['evidence_id']) for e in groups[key]]))
            elif stage in ('critique', 'revise'):
                scope = request['evidence'][0]['sq_id']
                messages.append((stage, scope, request['previous_public_messages']))
                assert all(g['sq_id']==scope for g in request['evidence'])
                if stage == 'critique':
                    result = dict(summary='Check sources', critiques=[
                        dict(target_call_id=key, stance='challenge', issue='Compare the passages')
                        for key in request['target_call_ids']])
                else:
                    ref = request['evidence'][0]['chunks'][0]['evidence_id']
                    result = dict(answer='Local finding', verified=True, failure_type='none',
                        supporting_evidence=[dict(sq_id=scope, evidence_id=ref)], verification_note='Cited evidence',
                        change_note='Reconciled the local claims', responses=[
                            dict(critique_call_id=key, accepted=True, response='Checked the citation')
                            for key in request['incoming_critique_call_ids']])
            else:
                refs = [json.loads(r) for r in re.findall(r'可直接复制的引用：(\{[^\n]+\})', prompt)]
                result = dict(answer='Audited answer', verified=True, failure_type='none',
                              supporting_evidence=refs[:1], verification_note='Cited evidence')
            return SimpleNamespace(content=json.dumps(result),
                usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})

    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda _: Chat())
    return queries, assessments, messages


@pytest.mark.parametrize('variant,mixed', [('subquestion_adaptive', False), ('subquestion_adaptive_lead', True)])
def test_published_subquestion_routes_and_local_inputs(workspace, tmp_path, monkeypatch, variant, mixed):
    queries, assessments, messages = mocked_models(monkeypatch, mixed)
    item, release = publish(workspace, variant)
    assert len(release['snapshot']['instances']) == (6 if mixed else 5)
    detail = execute(workspace, item, tmp_path)
    assert detail.run.status == 'completed', detail.run.error
    assert detail.run.final_state['verified']
    events = [e.payload for e in detail.events if e.event_type == 'route_decided']
    decisions = [e for e in events if e['stage_id']=='diagnose']
    assert [e['target'] for e in decisions] == (['supplement','propose'] if mixed else ['review'])
    if not mixed:
        assert all(a['next_action']=='preserve' for a in decisions[0]['subquestion_routes'])
        assert len(queries)==1 and not messages
        assert detail.run.metrics.llm_call_count==2  # Planner is mocked independently.
        return
    assert queries[1:]==[[('sq_2','Lookup Amber institute opening year')]]
    assert [q['id'] for q in assessments[1]['unresolved_sub_questions']]==['sq_2','sq_3','sq_4']
    latest = {a['sq_id']: a for a in decisions[1]['subquestion_routes']}
    assert latest['sq_1']['next_action']=='preserve'
    assert latest['sq_2']['next_action']=='preserve'
    assert latest['sq_3']['next_action']==latest['sq_4']['next_action']=='debate'
    assert {(phase,key) for phase,key,_ in messages}=={(p,q) for p in ('critique','revise') for q in ('sq_3','sq_4')}
    assert len(messages)==8
    assert all(history and all(c['scope_id']==key for c in history) for _,key,history in messages)
    assert detail.run.metrics.llm_call_count==15


def test_missing_evidence_stops_after_one_lookup_without_debate(workspace, tmp_path, monkeypatch):
    queries, _, messages = mocked_models(monkeypatch, persist_gap=True)
    item, _ = publish(workspace, 'subquestion_adaptive')
    detail = execute(workspace, item, tmp_path)
    assert detail.run.status == 'completed'
    decisions = [e.payload for e in detail.events if e.event_type=='route_decided' and e.payload['stage_id']=='diagnose']
    assert [e['target'] for e in decisions]==['supplement','review']
    assert decisions[1]['subquestion_routes'][1]['next_action']=='unresolved'
    assert len(queries)==2 and not messages


def test_six_instance_release_runs_as_custom_evaluation_system(workspace, tmp_path, monkeypatch):
    mocked_models(monkeypatch)
    item, release = publish(workspace, 'subquestion_adaptive_lead')
    store = EvaluationStore(root=tmp_path/'eval')
    bank = store.import_bank('Scoped test', '', [
        dict(id='fixture', question='Where is Cedar Institute?', answer='Northbridge',
             context=[['Cedar Institute', ['Cedar Institute is in Northbridge.']]])])
    fields = JobRequest(name='Scoped test', bank_id=bank['bank_id'], bank_version=bank['version'],
                        targets=[dict(kind='system', system_id=item['system_id'], version=release['version'])])
    preflight = store.preflight(fields, workspace[1])
    assert preflight['planned_tasks']==1 and preflight['model_calls']==0
    job = store.create_job(fields, workspace[1])
    store.queue(job['job_id'])
    execute_job(store, job['job_id'], service_factory=RunService)
    result = store.job(job['job_id'])
    assert result['status']=='completed'
    assert result['progress']['completed']==1


def test_experiment_cannot_bypass_scope_contract():
    spec = deepcopy(next(t['spec'] for t in protocol_templates() if t['template_id']=='subquestion_adaptive'))
    spec['stages'][4]['reads'].remove('diagnose')
    with pytest.raises(ValueError, match='读取范围'):
        parse_protocol(spec)
