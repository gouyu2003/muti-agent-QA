"""Structured public collaboration messages, with evidence checked separately."""
import json
from typing import Literal
from pydantic import Field, model_validator
from src.runtime.specs import StrictSpec
from src.agents import answer_validator
from src.agents.structured_output import SchemaViolation, invoke_json


from src.runtime.protocol_agents import BEST_EFFORT_ANSWER, Reference, public_messages, has_candidate, preserve_candidate


class Challenge(StrictSpec):
    target_call_id: str = Field(min_length=1, max_length=100)
    stance: Literal['agree', 'challenge', 'missing']
    issue: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=30)


class Critique(StrictSpec):
    critiques: list[Challenge] = Field(min_length=1, max_length=3)
    summary: str = Field(min_length=1, max_length=3000)


class Response(StrictSpec):
    critique_call_id: str = Field(min_length=1, max_length=100)
    accepted: bool
    response: str = Field(min_length=1, max_length=2000)


class Revision(StrictSpec):
    answer: str = Field(max_length=8000)
    verified: bool
    failure_type: Literal['none', 'insufficient', 'conflict']
    supporting_evidence: list[Reference] = Field(default_factory=list, max_length=50)
    verification_note: str = Field(min_length=1, max_length=3000)
    responses: list[Response] = Field(default_factory=list, max_length=6)
    change_note: str = Field(min_length=1, max_length=3000)


def current_opinions(reads):
    result = {}
    for call in reads:
        if call['kind'] not in ('propose', 'revise'): continue
        old = result.get(call['agent_id'])
        if old is None or (call['kind'] == 'revise' and (old['kind'] != 'revise' or call['round'] >= old['round'])):
            result[call['agent_id']] = call
    return result


def debate_message(stage, agent_id, config, input_data, local, usage):
    shared = input_data.get('shared_protocol') == 'debate'
    opinions = current_opinions(input_data['reads'])
    peer_ids = input_data.get('peer_ids', [])
    targets = {opinions[key]['call_id'] for key in peer_ids if key in opinions}
    mine = {c['call_id'] for c in input_data['reads'] if c['agent_id'] == agent_id and c['kind'] in ('propose', 'revise')}
    incoming = {c['call_id'] for c in input_data['reads'] if c['kind'] == 'critique'
                and any(ch['target_call_id'] in mine for ch in c['output'].get('critiques', []))}
    known = {(g['sq_id'], c['evidence_id']) for g in local['evidence_chunks'] for c in g['chunks']}
    evidence_ids = {e for _, e in known}
    contract = Critique if stage.kind == 'critique' else Revision
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps({
        'stage': stage.kind, 'agent_id': agent_id, 'question': input_data['question'],
        'instructions': stage.instructions, 'previous_public_messages': (
            public_messages(input_data['reads'], {'propose', 'critique', 'revise'}) if shared else input_data['reads']),
        'target_call_ids': sorted(targets), 'incoming_critique_call_ids': sorted(incoming),
        'evidence': local['evidence_chunks'], 'output_schema': contract.model_json_schema(),
        'rules': 'Return only the specified JSON. Opinions are not facts. Agree honestly when evidence agrees; do not invent disagreement. '
                 'Critique every target_call_id once using supplied evidence_ids, or flag missing evidence. '
                 'For revision respond to each incoming_critique_call_id once, explain accepted/rejected changes, '
                 'preserve unsupported uncertainties, and cite only exact supplied sq_id/evidence_id pairs.'
                 + (' ' + BEST_EFFORT_ANSWER if shared and stage.kind == 'revise' else '')}, ensure_ascii=False)
    def validate(data):
        msg = contract.model_validate(data)
        if stage.kind == 'critique':
            ids = [c.target_call_id for c in msg.critiques]
            if not targets or set(ids) != targets or len(set(ids)) != len(ids):
                raise SchemaViolation('critique_targets_mismatch', '质疑目标必须完整且唯一地对应当前同伴观点。', 'critiques.target_call_id')
            if any(not set(c.evidence_ids) <= evidence_ids for c in msg.critiques):
                raise SchemaViolation('critique_unknown_evidence', '质疑引用了未提供的证据，请复制现有证据标识。', 'critiques.evidence_ids')
        else:
            ids = [r.critique_call_id for r in msg.responses]
            if set(ids) != incoming or len(ids) != len(set(ids)):
                raise SchemaViolation('revision_responses_mismatch', '修订必须回应每条针对本人的质疑，不能遗漏或重复。', 'responses.critique_call_id')
            if (has_candidate(msg.answer) if shared else msg.answer.strip()) and not msg.supporting_evidence:
                raise SchemaViolation('revision_missing_citation', '修订答案必须附可追溯引用。', 'supporting_evidence')
            if any((r.sq_id, r.evidence_id) not in known for r in msg.supporting_evidence):
                raise SchemaViolation('revision_unknown_citation', '修订引用无法定位，请复制已提供的子问题和证据标识。', 'supporting_evidence')
    result, diagnostics = invoke_json(answer_validator.default_llm(config), prompt,
        config.get('failure_handling', {}).get('max_retries', 2), usage, validate=validate,
        max_tokens=config['model_config']['max_tokens'])
    if result is None:
        from src.runtime.protocol_runtime import ProtocolExecutionError
        raise ProtocolExecutionError('专家未返回合法的质疑或修订消息。')
    result = contract.model_validate(result).model_dump()
    if stage.kind == 'revise':
        parsed = answer_validator.parse_verification(json.dumps(result), local, require_citations=True)
        if shared and agent_id in opinions:
            preserve_candidate(parsed, local, [opinions[agent_id]['output']])
        result.update(parsed)
    return {**result, 'model_diagnostics': diagnostics,
            **({} if shared else {'evidence_chunks': local['evidence_chunks']})}
