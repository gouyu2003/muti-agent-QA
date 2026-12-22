"""Compile constrained stages to LangGraph; preserve every invocation separately."""
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
from copy import deepcopy
from contextvars import copy_context
from dataclasses import asdict
import json
from threading import RLock
from time import monotonic
from typing import Annotated, Any, NotRequired, TypedDict
from uuid import uuid4

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from src.agents.planner import planner_fn
from src.agents.retriever import retriever_fn
from src.agents.answer_validator import answer_validator_fn
from src.runtime.nodes import evidence_ids
from src.runtime.protocols import parse_protocol, compile_protocol
from src.runtime.subquestion_protocol import FAMILY as SUBQUESTION_FAMILY, SCOPED_STAGES
from src.runtime.system import retriever_from_snapshot
from src.state import merge_expert_results
from src.model_errors import ModelRequestError
from src.observability import observe


class ProtocolExecutionError(RuntimeError):
    pass


class ProtocolState(TypedDict):
    question: str
    protocol_calls: NotRequired[Annotated[dict[str, Any], merge_expert_results]]
    stage_visits: NotRequired[dict[str, int]]
    next_stage: NotRequired[str]
    limit_reached: NotRequired[bool]
    retry_counters: NotRequired[dict[str, int]]


class ResourceGuard:
    def __init__(self, limits, cancelled):
        self.limits, self.cancelled = limits, cancelled
        self.started = monotonic()
        self.lock = RLock()
        self.nodes = self.llm_calls = self.reserved = 0

    def check(self):
        if self.cancelled.is_set(): raise ProtocolExecutionError('协议运行已停止。')
        if monotonic() - self.started >= self.limits.timeout_seconds:
            raise ProtocolExecutionError('协议运行超过时间上限。')

    def start_node(self):
        with self.lock:
            self.check()
            if self.nodes >= self.limits.max_node_calls: raise ProtocolExecutionError('协议节点调用预算已耗尽。')
            self.nodes += 1
            return self.nodes

    def reserve(self, prompt, *, max_tokens):
        with self.lock:
            self.check()
            # UTF-8 bytes plus requested output tokens are conservative reservations,
            # not claimed provider usage. Reservations include failed/empty retries.
            estimate = len(prompt.encode('utf-8')) + max_tokens
            if self.llm_calls >= self.limits.max_llm_calls: raise ProtocolExecutionError('协议模型调用预算已耗尽。')
            if self.reserved + estimate > self.limits.max_reserved_tokens: raise ProtocolExecutionError('协议 Token 预留预算已耗尽。')
            self.llm_calls += 1
            self.reserved += estimate

    def remaining(self):
        self.check()
        return max(.01, min(self.limits.node_timeout_seconds, self.limits.timeout_seconds - (monotonic() - self.started)))


def latest_reads(state, stage, version='1'):
    calls = list(state.get('protocol_calls', {}).values())
    chosen = []
    for key in stage.reads:
        candidates = [c for c in calls if c['stage_id'] == key and c['status'] == 'completed']
        if candidates:
            round_no = max(c['round'] for c in candidates)
            fields = ('call_id', 'agent_id', 'stage_id', 'round', 'kind', 'output') + (('invocation_index',) if version == '2' else ())
            chosen.extend({k: deepcopy(c[k]) for k in fields} |
                          {k: c[k] for k in ('scope_id', 'scope_question') if k in c}
                          for c in candidates if c['round'] == round_no or c['kind'] == 'dispatch')
    # Evaluation-only provenance must not duplicate evidence in model prompts or
    # bypass share_evidence=False. The original call output remains in the trace.
    for call in chosen:
        call['output'].pop('retrieved_evidence_chunks', None)
    return deepcopy(sorted(chosen, key=lambda c: c['invocation_index']) if version == '2' else chosen)


def local_state(question, reads, share_evidence=True):
    local = {'question': question, 'sub_questions': [{'id': 'sq_1', 'question': question, 'keywords': [], 'depends_on': []}]}
    groups = {}
    for c in reads:
        output = c['output']
        for key in ('failure_type', 'verified', 'conflict_flag', 'conflict_note', 'conflict_pairs',
                    'retrieval_supplement_request', 'insufficient_sq_ids'):
            if key in output: local[key] = deepcopy(output[key])
        if output.get('sub_questions'): local['sub_questions'] = deepcopy(output['sub_questions'])
        if share_evidence:
            for group in output.get('evidence_chunks', []):
                target = groups.setdefault(group['sq_id'], {**group, 'chunks': []})
                ids = {v.get('evidence_id') for v in target['chunks']}
                target['chunks'].extend(deepcopy(v) for v in group['chunks'] if v.get('evidence_id') not in ids)
    local['evidence_chunks'] = list(groups.values())
    for g in local['evidence_chunks']: g['sufficiency'] = 'unknown'
    local['expert_results'] = {c['call_id']: c['output'] for c in reads if c['kind'] in ('propose', 'dispatch', 'revise')}
    return local


def execute_phase(stage, agent_id, config, source, input_data, usage):
    local = local_state(input_data['question'], input_data['reads'], stage.share_evidence)
    local.update(input_data.get('retry_counters', {}))
    shared = input_data.get('shared_protocol')
    research = input_data.get('subquestion_protocol')
    if stage.kind == 'diagnose':
        from src.runtime import subquestion_collaboration
        return subquestion_collaboration.diagnose(stage, config, local, subquestion_collaboration.last_assessments(input_data['reads']), usage)
    if input_data.get('assessment'):
        from src.runtime import subquestion_collaboration
        assessment = input_data['assessment']
        local['evidence_chunks'] = subquestion_collaboration.scope_evidence(local['evidence_chunks'], assessment)
        local['sub_questions'] = [q for q in local['sub_questions'] if q['id'] == assessment['sq_id']]
    if stage.instructions and stage.kind in ('plan', 'review'):
        config['model_config']['system_prompt'] += '\n本次阶段任务：' + stage.instructions
    if stage.kind == 'lead':
        from src.runtime.protocol_agents import lead_decision
        return lead_decision(config, input_data, usage, ledger=local if shared == 'lead' else None)
    if shared == 'debate':
        from src.runtime.protocol_agents import BEST_EFFORT_ANSWER, debate_message
        if stage.kind == 'propose' and stage.share_evidence:
            if stage.instructions:
                config['model_config']['system_prompt'] += '\n本次阶段任务：' + stage.instructions
            config['model_config']['system_prompt'] += '\n' + input_data['reasoning_instruction'] + '\n' + BEST_EFFORT_ANSWER
            return answer_validator_fn(local, agent_config=config, usage_collector=usage, require_citations=True)
        if stage.kind in ('critique', 'revise'):
            return debate_message(stage, agent_id, config, input_data, local, usage)
    if stage.kind in ('propose', 'dispatch', 'critique', 'revise', 'answer', 'retrieve', 'supplement'):
        retriever = retriever_from_snapshot({'source': source, 'retrieval_mode': source.get('retrieval_mode')},
                                            remaining=usage.after_invoke if usage else None)
    if stage.kind in ('propose', 'dispatch', 'critique', 'revise', 'answer'):
        task = input_data['task']
        if stage.kind == 'dispatch':
            local['sub_questions'] = [dict(id=task['task_id'], question=task['instruction'], keywords=[], depends_on=[])]
        retrieval = retriever_fn(local, retriever=retriever, agent_config=config)
        own = evidence_ids(retrieval['evidence_chunks'])
        local = local_state(input_data['question'], input_data['reads'] + [dict(kind='retrieve', call_id='local', output={'evidence_chunks': own})], stage.share_evidence)
        # Own retrieved evidence is always visible even when peer sharing is off.
        if not stage.share_evidence: local['evidence_chunks'] = own
        if stage.kind in ('critique', 'revise'):
            from src.runtime.protocol_agents import debate_message
            return {**debate_message(stage, agent_id, config, input_data, local, usage),
                    'retrieved_evidence_chunks': own}
        if stage.kind == 'dispatch':
            local['sub_questions'] = [dict(id=task['task_id'], question=task['instruction'], keywords=[], depends_on=[])]
            config['model_config']['system_prompt'] += '\n本次分派的具体任务：' + task['instruction'] + '\n只回答该任务，完整问题由审核者汇总。'
        elif stage.instructions:
            config['model_config']['system_prompt'] += '\n本次阶段任务：' + stage.instructions
        result = answer_validator_fn(local, agent_config=config, usage_collector=usage, expert_mode=stage.kind != 'answer', require_citations=True)
        return {**result, 'evidence_chunks': local['evidence_chunks'], 'retrieved_evidence_chunks': own,
                **({'sub_questions': local['sub_questions']} if stage.kind == 'answer' else {})}
    if stage.kind == 'plan': return planner_fn(local, agent_config=config, usage_collector=usage)
    if stage.kind in ('retrieve', 'supplement'):
        if stage.kind == 'supplement':
            from src.runtime import subquestion_collaboration
            local['sub_questions'] = [
                dict(id=a['sq_id'], question=a['query'], keywords=[], depends_on=[])
                for a in subquestion_collaboration.last_assessments(input_data['reads']) if a['status'] == 'missing'
            ]
        if stage.instructions:
            local['sub_questions'] = [{**sq, 'keywords': [*sq.get('keywords', []), stage.instructions]} for sq in local['sub_questions']]
        result = retriever_fn(local, retriever=retriever, agent_config=config)
        result['evidence_chunks'] = evidence_ids(result['evidence_chunks'])
        result['retrieved_evidence_chunks'] = deepcopy(result['evidence_chunks'])
        return result
    if stage.kind == 'review':
        reads = input_data['reads']
        collaboration = reads
        if shared or research:
            from src.runtime.protocol_agents import BEST_EFFORT_ANSWER, preserve_candidate, public_messages
            collaboration = public_messages(reads, {'diagnose', 'revise'} if research else {'lead', 'dispatch', 'revise'})
            local.pop('expert_results', None)
            config['model_config']['system_prompt'] += '\n' + BEST_EFFORT_ANSWER
            if research:
                config['model_config']['system_prompt'] += (
                    '\nUse supported subquestion findings to bridge the original question. '
                    'Local revisions are candidates for their labeled subquestion only. Resolve them against the source evidence. '
                    'Return exactly the requested entity, number or attribute without extra qualifiers. '
                    'Keep a necessary unsupported link unverified. A bridge entity alone is not a final answer.'
                )
        config['model_config']['system_prompt'] += '\n协作背景（观点不是事实证据）：' + json.dumps(collaboration, ensure_ascii=False)
        result = answer_validator_fn(local, agent_config=config, usage_collector=usage, require_citations=True)
        if shared == 'lead':
            candidates = [{**c['output'], 'answer': c['output']['summary']} for c in reads
                          if c['kind'] == 'lead' and c['output']['action'] == 'review']
            preserve_candidate(result, local, candidates)
        if shared == 'debate':
            revisions_by_agent = sorted((c for c in reads if c['kind'] == 'revise'),
                                        key=lambda c: (not c['output']['verified'], c['agent_id']))
            preserve_candidate(result, local, [c['output'] for c in revisions_by_agent])
        revisions = [c['output'].get('answer', '').strip().casefold() for c in reads if c['kind'] == 'revise']
        if revisions and not research:
            result['consensus_status'] = 'agreement' if all(revisions) and len(set(revisions)) == 1 else 'disagreement' if any(revisions) else 'insufficient'
        return {**result, 'evidence_chunks': local['evidence_chunks'], 'sub_questions': local['sub_questions']}
    raise ProtocolExecutionError('协议阶段能力尚未注册。')


def build_protocol_graph(context, usage):
    snapshot = context.config_snapshot
    plan = compile_protocol(snapshot['protocol_document']['spec'], snapshot['protocol_bindings'], snapshot['instances'])
    if plan != snapshot['protocol_plan']: raise ProtocolExecutionError('协议编译结果不一致。')
    spec = parse_protocol(plan['spec'])
    v2 = spec.language_version == '2'
    research = v2 and spec.family == SUBQUESTION_FAMILY
    stages = {s.stage_id: s for s in spec.stages}
    guard = ResourceGuard(spec.limits, usage.cancelled)
    graph = StateGraph(ProtocolState)

    def run_stage(stage, state):
        guard.check()
        writer = get_stream_writer()
        round_no = state.get('stage_visits', {}).get(stage.stage_id, 0) + 1
        reads = latest_reads(state, stage, spec.language_version)
        shared = (v2 and spec.family in ('lead', 'debate')
                  and any(stages[key].kind == 'retrieve' for key in stage.reads))
        counters = {**{'retrieval_retry_count': 0, 'plan_retry_count': 0}, **state.get('retry_counters', {})}
        tasks = [{'agent_id': key, 'task_id': f'{stage.stage_id}_{round_no}_{i}', 'instruction': stage.instructions}
                 for i, key in enumerate(plan['bindings'][stage.slot])]
        if research and stage.kind in SCOPED_STAGES:
            from src.runtime import subquestion_collaboration
            scopes = [a for a in subquestion_collaboration.last_assessments(reads) if a['status'] == 'conflict']
            tasks = [{**task, 'task_id': f'{task["task_id"]}_{i}', 'assessment': a}
                     for i, a in enumerate(scopes) for task in tasks]
            if not tasks:
                raise ProtocolExecutionError('局部辩论缺少已定位的冲突子问题。')
        if stage.kind == 'dispatch':
            decisions = [c for c in reads if c['kind'] == 'lead']
            if not decisions or decisions[-1]['output'].get('action') != 'dispatch':
                raise ProtocolExecutionError('分派阶段缺少本轮 Lead 决定。')
            tasks = deepcopy(decisions[-1]['output']['tasks'])
            if not tasks or any(t['agent_id'] not in plan['bindings'][stage.slot] for t in tasks):
                raise ProtocolExecutionError('分派目标不属于本阶段专家槽位。')
        outputs = {}

        def invoke(task):
            agent_id = task['agent_id']
            invocation_index = guard.start_node()
            config = deepcopy(snapshot['agents'][agent_id])
            config['_request_timeout'] = guard.remaining()
            call_id = str(uuid4())
            metadata = dict(call_id=call_id, invocation_index=invocation_index, agent_id=agent_id, stage_id=stage.stage_id, round=round_no,
                            task_id=task['task_id'], kind=stage.kind, agent_name=config['agent_name'], agent_type=config['role'])
            input_data = dict(question=state['question'], task=deepcopy(task), reads=deepcopy(reads))
            if v2: input_data['retry_counters'] = dict(counters)
            assessment = task.get('assessment') if research else None
            if research:
                input_data['subquestion_protocol'] = True
            if assessment:
                scope_id, question = assessment['sq_id'], assessment['question']
                metadata.update(scope_id=scope_id, scope_question=question)
                input_data.update(question=question, assessment=deepcopy(assessment),
                    reads=[c for c in input_data['reads'] if c.get('scope_id') in (None, scope_id)])
            if shared or assessment:
                input_data['shared_protocol'] = 'debate' if assessment else spec.family
                if input_data['shared_protocol'] == 'debate' and stage.kind == 'propose':
                    perspectives = (
                        'Trace the sub-questions forward. Link each supported fact to the next hop and derive a direct answer.',
                        'Work backward from plausible candidates. Check ambiguous entity names, dates and conditions, and rule out distractors.',
                        'Cross-check the decisive relations from separate passages. Test plausible alternatives against each required hop.',
                    )
                    input_data['reasoning_instruction'] = perspectives[plan['bindings'][stage.slot].index(agent_id)]
            if not stage.share_evidence:
                for read in input_data['reads']:
                    for field in ('evidence_chunks', 'supporting_evidence'): read['output'].pop(field, None)
            if stage.kind == 'critique':
                participants = plan['bindings'][stage.slot]
                input_data['peer_ids'] = [k for k in participants if k != agent_id] if stage.peer_policy == 'all' else [participants[(participants.index(agent_id) + 1) % len(participants)]]
            if stage.kind == 'lead':
                input_data['candidates'] = [dict(agent_id=k, name=c['agent_name'], description=c.get('description', ''))
                    for k, c in snapshot['agents'].items() if c['role'] == 'expert']
            writer(dict(event_type='node_started', node=agent_id, cycle=round_no, payload={**metadata, 'input': input_data}))
            child = usage.for_agent(agent_id).for_agent(call_id)
            child.identifiers = {k: metadata[k] for k in ('call_id', 'agent_id', 'stage_id', 'round', 'task_id')}
            start = monotonic()
            def remaining():
                left = spec.limits.node_timeout_seconds - (monotonic() - start)
                if left <= 0: raise ProtocolExecutionError('协议任务超过时间上限。')
                return min(left, guard.remaining())
            def reserve(prompt):
                remaining()
                guard.reserve(prompt, max_tokens=config['model_config'].get('max_tokens', 0))
            child.before_invoke = reserve
            child.after_invoke = remaining
            child.invoke_adapter = lambda chat, prompt: chat.invoke(prompt, timeout=remaining())
            with usage.running_node(), observe('node', **{k: v for k, v in metadata.items() if k != 'kind'}):
                try:
                    source = snapshot.get('sources', {}).get(agent_id)
                    if source is not None and snapshot.get('retrieval_mode'):
                        source = {**source, 'retrieval_mode': snapshot['retrieval_mode']}
                    result = execute_phase(stage, agent_id, config, source, input_data, child)
                    if v2 and stage.kind in ('plan', 'retrieve', 'review'): result.update(counters)
                    guard.check()
                    if monotonic() - start > spec.limits.node_timeout_seconds:
                        raise ProtocolExecutionError('协议任务超过时间上限。')
                except Exception as exc:
                    failed = {**metadata, 'input': input_data, 'output': {'error': str(exc) if isinstance(exc, ProtocolExecutionError) else '协议任务执行失败。'},
                              'status': 'failed', 'usage': asdict(child.snapshot())}
                    if isinstance(exc, ModelRequestError):
                        failed['output'].update(error=str(exc), request_error=exc.diagnostic)
                    usage.record_output(call_id, {'protocol_calls': {call_id: failed}})
                    raise
                call = {**metadata, 'input': input_data, 'output': result, 'status': 'completed', 'usage': asdict(child.snapshot())}
                update = {'protocol_calls': {call_id: call}}
                if stage.kind == 'review' or (v2 and stage.kind == 'answer'): update.update(result)
                usage.record_output(call_id, update)
                writer(dict(event_type='node_completed', node=agent_id, cycle=round_no,
                            duration_ms=round((monotonic() - start) * 1000), payload={**metadata, 'output': update}))
                return call

        if stage.mode == 'parallel' and len(tasks) > 1:
            pool = ThreadPoolExecutor(max_workers=len(tasks))
            try:
                futures = [pool.submit(copy_context().run, invoke, t) for t in tasks]
                for future in as_completed(futures, timeout=guard.remaining()):
                    call = future.result(); outputs[call['call_id']] = call
            except FuturesTimeout as exc:
                usage.cancelled.reason = 'timeout'
                usage.cancelled.set()
                raise ProtocolExecutionError('协议任务超过时间上限。') from exc
            except BaseException:
                usage.cancelled.set()
                raise
            finally: pool.shutdown(wait=True, cancel_futures=True)
        else:
            for task in tasks:
                call = invoke(task); outputs[call['call_id']] = call
        visits = {**state.get('stage_visits', {}), stage.stage_id: round_no}
        result = next(iter(outputs.values()))['output']
        assessments = result['assessments'] if research and stage.kind == 'diagnose' else []
        statuses = {a['status'] for a in assessments}
        target, reason = None, None
        priority = {'subquestions_missing': -1, 'fallback': 1} if assessments else {'fallback': 1}
        for route in sorted(stage.routes, key=lambda r: priority.get(r.condition, 0)):
            match = (route.condition in ('always', 'fallback') or (route.condition == 'verified' and result.get('verified') is True)
                or (route.condition == 'unverified' and result.get('verified') is not True)
                or (route.condition == 'lead_dispatch' and result.get('action') == 'dispatch')
                or (route.condition == 'lead_review' and result.get('action') == 'review')
                or (route.condition == 'subquestions_missing' and 'missing' in statuses and not visits.get(route.target))
                or (route.condition == 'subquestions_conflict' and 'conflict' in statuses)
                or (v2 and route.condition == 'debate_continue' and round_no < stage.max_visits)
                or (v2 and route.condition == 'insufficient_retry' and not result.get('verified') and result.get('failure_type') == 'insufficient' and counters['retrieval_retry_count'] < spec.retry_limits.retrieval)
                or (v2 and route.condition == 'conflict_retry' and not result.get('verified') and result.get('failure_type') == 'conflict' and counters['plan_retry_count'] < spec.retry_limits.planning))
            if match:
                target, reason = route.target, route.condition
                if reason == 'insufficient_retry': counters['retrieval_retry_count'] += 1
                if reason == 'conflict_retry': counters['plan_retry_count'] += 1
                break
        if target is None: raise ProtocolExecutionError('没有合法的阶段出口。')
        termination = None
        if target != 'END' and visits.get(target, 0) >= stages[target].max_visits:
            target, reason = stages[target].on_limit, 'max_visits'
            if target != 'END' and visits.get(target, 0) >= stages[target].max_visits: target = 'END'
        limit_reached = state.get('limit_reached', False) or reason == 'max_visits'
        if target == 'END': termination = 'max_visits' if limit_reached else 'completed'
        state_update = {'termination_reason': termination} if termination else {}
        if v2: state_update.update(counters)
        if termination and stage.kind != 'review' and not (v2 and stage.kind == 'answer'):
            state_update.update(verified=False, verification_note='达到执行上限，新增工作尚未完成最终审核。')
        route_trace = dict(stage_id=stage.stage_id, round=round_no, target=target, reason=reason,
                           dispatched_tasks=deepcopy(tasks), state_update=state_update)
        if assessments:
            from src.runtime import subquestion_collaboration
            route_trace['subquestion_routes'] = subquestion_collaboration.route_snapshot(assessments, reason)
        writer(dict(event_type='route_decided', node=None, cycle=round_no, payload=route_trace))
        return {'protocol_calls': outputs, 'stage_visits': visits, 'next_stage': target, 'limit_reached': limit_reached,
                **({'retry_counters': counters} if v2 else {})}

    for stage in spec.stages:
        graph.add_node(stage.stage_id, lambda state, stage=stage: run_stage(stage, state))
        targets = set(stages) if not v2 else {r.target for r in stage.routes}
        if v2:
            targets |= {stages[key].on_limit for key in list(targets) if key != 'END'}
        graph.add_conditional_edges(stage.stage_id, lambda state: state['next_stage'],
                                    {**{key: key for key in targets if key != 'END'}, 'END': END})
    graph.add_edge(START, spec.entry_stage)
    compiled = graph.compile()
    compiled.stream_eager = True
    return compiled
