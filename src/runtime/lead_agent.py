"""Structured public collaboration messages, with evidence checked separately."""
import json
from typing import Literal
from pydantic import Field, model_validator
from src.runtime.specs import StrictSpec
from src.agents import answer_validator
from src.agents.structured_output import SchemaViolation, invoke_json


from src.runtime.protocol_agents import Reference, public_messages


class Assignment(StrictSpec):
    task_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    agent_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    instruction: str = Field(min_length=1, max_length=2000)


class LeadDecision(StrictSpec):
    action: Literal['dispatch', 'review']
    tasks: list[Assignment] = Field(default_factory=list, max_length=3)
    summary: str = Field(default='', max_length=6000)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def valid_tasks(self):
        if (self.action == 'dispatch') != bool(self.tasks):
            raise SchemaViolation('action_tasks_mismatch', 'dispatch 必须包含任务，review 不得包含任务。', 'tasks')
        if len({t.task_id for t in self.tasks}) != len(self.tasks):
            raise SchemaViolation('duplicate_task_id', '本轮任务 ID 不能重复。', 'tasks')
        if any(not t.instruction.strip() for t in self.tasks):
            raise SchemaViolation('blank_instruction', '任务内容不能为空。', 'tasks')
        if self.action == 'review' and not self.summary.strip():
            raise SchemaViolation('missing_summary', '提交审核时需给出汇总答案。', 'summary')
        return self


class LedgerDecision(LeadDecision):
    supporting_evidence: list[Reference] = Field(default_factory=list, max_length=50)


def lead_decision(config, input_data, usage, *, ledger=None):
    candidates = {c['agent_id'] for c in input_data['candidates']}
    can_review = ledger is not None or any(c['kind'] == 'dispatch' for c in input_data['reads'])
    contract = LedgerDecision if ledger is not None else LeadDecision
    schema = contract.model_json_schema()
    schema['$defs']['Assignment']['properties']['agent_id']['enum'] = sorted(candidates)
    examples = {}
    if candidates:
        examples['dispatch'] = {'action': 'dispatch', 'tasks': [{
            'task_id': 'lookup_1', 'agent_id': input_data['candidates'][0]['agent_id'],
            'instruction': 'Find the specific fact assigned to this expert in its bound materials.'}],
            'summary': '', 'reason': 'This expert covers the required fact.'}
    if can_review:
        examples['review'] = {'action': 'review', 'tasks': [],
            'summary': 'Summarize only facts actually supported by completed_results; state any missing facts.',
            'reason': 'The available expert results are ready for review.'}
    request = {
        'stage': 'lead', 'question': input_data['question'], 'instructions': input_data['task']['instruction'],
        'candidates': input_data['candidates'], 'completed_results': input_data['reads'],
        'output_contract': schema, 'format_examples': examples,
        'allowed_actions': ['dispatch', 'review'] if can_review else ['dispatch'],
        'rules': 'Return exactly one JSON object matching output_contract, with no Markdown or extra fields. '
                 'action must be exactly dispatch or review, never the phrase "dispatch or review". '
                 'On the first turn you MUST dispatch; review is allowed only after completed expert results exist. '
                 'Dispatch 1 to 3 concrete tasks only to relevant registered candidates. Copy agent_id exactly, not the name. '
                 'Use unique task_id values matching ^[A-Za-z][A-Za-z0-9_-]{0,63}$. Instructions must not be blank. '
                 'The examples demonstrate format only: select experts and write tasks for the actual question. '
                 'Never claim evidence not supplied. After inspecting results, dispatch missing work or review with '
                 'tasks=[] and a nonblank concise summary. Always provide a nonempty reason.'}
    if ledger is not None:
        request.update(
            plan=ledger['sub_questions'], evidence=ledger['evidence_chunks'],
            completed_results=public_messages(input_data['reads'], {'dispatch'}),
            rules=(
                'Return one JSON object matching output_contract. In reason, record the facts already established '
                'and the bridge entity, comparison item, or target attribute still missing. Review immediately '
                'if the necessary facts are present, including on the first turn. Dispatch only for a remaining '
                'gap and avoid repeating completed work. In every instruction, name the concrete entity already '
                'found (or a named entity from the question when the bridge is unknown) and the target fact or '
                'attribute to retrieve. The instruction itself is the search query. Use registered agent IDs and '
                'distinct task IDs. For review, return tasks=[] and put the best short English candidate in '
                'summary, with exact supplied sq_id/evidence_id pairs in supporting_evidence. Explain uncertainty '
                'in reason. Use "No supported candidate" in summary only if the supplied evidence offers no lead.'
            ),
            format_examples={
                'dispatch': {'action': 'dispatch', 'tasks': [{
                    'task_id': 'lookup_1', 'agent_id': input_data['candidates'][0]['agent_id'],
                    'instruction': 'What city is Cedar Institute located in?'}],
                    'summary': '', 'reason': 'First hop identifies Cedar Institute. Its city is missing.'},
                'review': {'action': 'review', 'tasks': [], 'summary': 'Northbridge',
                           'reason': 'The institution and its city are both grounded in the supplied evidence.'},
            },
        )
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps(request, ensure_ascii=False)
    def validate(data):
        decision = contract.model_validate(data)
        for index, task in enumerate(decision.tasks):
            if task.agent_id not in candidates:
                raise SchemaViolation('unregistered_agent', '目标专家未注册，请原样复制 candidates 中的 agent_id。', f'tasks.{index}.agent_id')
        if decision.action == 'review' and not can_review:
            raise SchemaViolation('review_before_dispatch', '至少完成一轮专家任务后才能汇总；本轮必须 dispatch。', 'action')
    result, diagnostics = invoke_json(answer_validator.default_llm(config), prompt,
        config.get('failure_handling', {}).get('max_retries', 2), usage, validate=validate,
        max_tokens=config['model_config']['max_tokens'])
    if result is None:
        from src.runtime.protocol_runtime import ProtocolExecutionError
        issues = diagnostics['calls'][-1].get('validation_errors', [])
        detail = '；'.join(f"{e['path']}: {e['message']}" for e in issues[:3])
        raise ProtocolExecutionError('Lead 未返回合法的分派决定。' + (f'最后一次校验：{detail}' if detail else ''))
    return {**contract.model_validate(result).model_dump(), 'model_diagnostics': diagnostics}


