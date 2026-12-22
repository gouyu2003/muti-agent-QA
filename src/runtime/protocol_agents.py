"""Structured public collaboration messages, with evidence checked separately."""
import json
from typing import Literal
from pydantic import Field, model_validator
from src.runtime.specs import StrictSpec
from src.agents import answer_validator
from src.agents.structured_output import SchemaViolation, invoke_json


BEST_EFFORT_ANSWER = (
    'For this HotpotQA question, answer with the best short English candidate supported by the supplied evidence. '
    'Keep the candidate and its citations when a necessary link is uncertain. Set verified=false and explain the '
    'specific gap or conflict and the strength of the evidence in verification_note. '
    'Use an empty answer only when the evidence offers no defensible candidate. Never output a refusal such as '
    '"insufficient", "unable to determine", or "无法判断" in answer.'
)


class Reference(StrictSpec):
    sq_id: str = Field(min_length=1, max_length=100)
    evidence_id: str = Field(min_length=1, max_length=100)


def public_messages(reads, kinds):
    return [{**call, 'output': {k: v for k, v in call['output'].items()
                              if k not in ('evidence_chunks', 'model_diagnostics')}}
            for call in reads if call['kind'] in kinds]


def has_candidate(answer):
    return answer.strip().casefold().rstrip('.!。') not in {
        '', 'insufficient', 'insufficient evidence', 'unable to determine', 'cannot determine',
        'unknown', '无法判断', '证据不足', 'no supported candidate',
    }


def preserve_candidate(result, local, candidates):
    if has_candidate(result['answer']):
        return
    answer, citations = '', []
    for candidate in candidates:
        if not has_candidate(candidate.get('answer', '')):
            continue
        parsed = answer_validator.parse_verification(json.dumps(candidate), local)
        if parsed['supporting_evidence']:
            answer, citations = parsed['answer'], parsed['supporting_evidence']
            break
    if result['answer'] or answer:
        result.update(answer=answer, supporting_evidence=citations, verified=False)
        if result['failure_type'] == 'none':
            result['failure_type'] = 'insufficient'
        if answer:
            result['verification_note'] += ' Retained an earlier cited candidate as a tentative answer.'


def __getattr__(name):
    # Preserve the original imports while loading only the selected method.
    if name in {"LeadDecision", "LedgerDecision", "Assignment", "lead_decision"}:
        from src.runtime import lead_agent
        return getattr(lead_agent, name)
    if name in {"Challenge", "Critique", "Response", "Revision", "current_opinions", "debate_message"}:
        from src.runtime import debate_agent
        return getattr(debate_agent, name)
    raise AttributeError(name)
