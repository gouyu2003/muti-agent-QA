"""Assess and repair one evidence gap or conflict without reopening resolved hops."""

import json
from typing import Literal

from pydantic import Field

from src.agents import answer_validator
from src.agents.structured_output import SchemaViolation, invoke_json
from src.runtime.protocol_agents import Reference
from src.runtime.specs import StrictSpec


class Assessment(StrictSpec):
    sq_id: str
    status: Literal['supported', 'missing', 'conflict']
    answer: str = Field(default='', max_length=800)
    query: str = Field(default='', max_length=1000)
    reason: str = Field(min_length=1, max_length=1600)
    references: list[Reference] = Field(default_factory=list, max_length=10)


class Diagnosis(StrictSpec):
    assessments: list[Assessment] = Field(min_length=1, max_length=4)


def last_assessments(reads):
    return next((c['output']['assessments'] for c in reversed(reads) if c['kind'] == 'diagnose'), [])


def diagnose(stage, config, local, previous, usage):
    questions = {q['id']: q for q in local['sub_questions']}
    locked = {a['sq_id']: a for a in previous if a['status'] == 'supported'}
    pending = [q for key, q in questions.items() if key not in locked]
    if not pending:
        return {'assessments': list(locked.values())}

    known = {
        (group['sq_id'], chunk['evidence_id']): chunk
        for group in local['evidence_chunks'] for chunk in group['chunks']
    }
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps({
        'stage': 'diagnose',
        'question': local['question'],
        'instructions': stage.instructions,
        'unresolved_sub_questions': pending,
        'preserved_findings': list(locked.values()),
        'previous_assessments': [a for a in previous if a['sq_id'] not in locked],
        'evidence': local['evidence_chunks'],
        'output_schema': Diagnosis.model_json_schema(),
        'rules': 'Assess each unresolved subquestion exactly once. Keep preserved findings as context. '
                 'A supported answer requires a traceable source. Mark missing when a required fact is absent, '
                 'when the evidence applies to a different entity, or when only one side of a comparison is known. '
                 'For missing, write a specific retrieval query with the known entity and the exact missing attribute. '
                 'Use conflict only when at least two distinct supplied passages support incompatible claims '
                 'about the same entity and required attribute. Cite both passages. '
                 'Missing evidence, different entities and different answer formats do not constitute a conflict. '
                 'Return only the schema JSON.',
    }, ensure_ascii=False)
    pending_ids = {q['id'] for q in pending}

    def validate(data):
        items = Diagnosis.model_validate(data).assessments
        if {a.sq_id for a in items} != pending_ids or len(items) != len(pending_ids):
            raise SchemaViolation('diagnosis_scope_mismatch', '仅评估每个尚未解决的子问题一次。', 'assessments')
        for index, item in enumerate(items):
            refs = [(ref.sq_id, ref.evidence_id) for ref in item.references]
            path = f'assessments.{index}'
            if any(ref not in known for ref in refs):
                raise SchemaViolation('unknown_diagnosis_reference', '诊断须复制现有证据标识。', f'{path}.references')
            if item.status == 'supported' and (not item.answer.strip() or not refs):
                raise SchemaViolation('unsupported_subquestion', '已充分的子问题需要答案及可定位引用。', path)
            if item.status == 'missing' and not item.query.strip():
                raise SchemaViolation('missing_target_query', '证据缺口需要一个明确的补检查询。', f'{path}.query')
            if item.status == 'conflict':
                passages = {known[ref]['text'].strip().casefold() for ref in refs}
                if len(passages - {''}) < 2:
                    raise SchemaViolation('unfounded_conflict', '冲突需要引用两个不同的证据片段。', f'{path}.references')
    result, diagnostics = invoke_json(answer_validator.default_llm(config), prompt,
        config.get('failure_handling', {}).get('max_retries', 2), usage, validate=validate,
        max_tokens=config['model_config'].get('max_tokens'))
    assessed = dict(locked)
    if result is None:
        assessed.update({key: {'sq_id': key, 'status': 'undetermined', 'answer': '', 'query': '',
                              'references': [], 'reason': '结构化诊断未通过，交由最终审核。'}
                         for key in pending_ids})
    else:
        assessed.update({a.sq_id: a.model_dump() for a in Diagnosis.model_validate(result).assessments})
    return {
        'assessments': [{**assessed[key], 'question': q['question']} for key, q in questions.items()],
        'model_diagnostics': diagnostics,
    }


def scope_evidence(groups, assessment):
    references = {(r['sq_id'], r['evidence_id']) for r in assessment['references']}
    selected = []
    for group in groups:
        if group['sq_id'] == assessment['sq_id']:
            selected.append(group)
        else:
            anchors = [c for c in group['chunks'] if (group['sq_id'], c['evidence_id']) in references]
            if anchors:
                selected.append({**group, 'chunks': anchors})
    return selected


def route_snapshot(assessments, condition):
    actions = {'supported': 'preserve', 'missing': 'unresolved', 'conflict': 'unresolved', 'undetermined': 'unresolved'}
    if condition == 'subquestions_missing':
        actions.update(missing='supplement', conflict='defer')
    elif condition == 'subquestions_conflict':
        actions['conflict'] = 'debate'
    return [{**a, 'next_action': actions[a['status']]} for a in assessments]
