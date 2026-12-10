"""Graph contract for bounded subquestion collaboration."""

FAMILY = 'subquestion_adaptive'
SCOPED_STAGES = ('propose', 'critique', 'revise')

READS = {
    'plan': [],
    'retrieve': ['plan'],
    'diagnose': ['plan', 'retrieve', 'diagnose', 'supplement'],
    'supplement': ['plan', 'retrieve', 'diagnose'],
    'propose': ['plan', 'retrieve', 'diagnose', 'supplement'],
    'critique': ['plan', 'retrieve', 'diagnose', 'supplement', 'propose'],
    'revise': ['plan', 'retrieve', 'diagnose', 'supplement', 'propose', 'critique'],
    'review': ['plan', 'retrieve', 'diagnose', 'supplement', 'revise'],
}
ROUTES = {
    'plan': {'always': 'retrieve'},
    'retrieve': {'always': 'diagnose'},
    'diagnose': {'subquestions_missing': 'supplement', 'subquestions_conflict': 'propose', 'fallback': 'review'},
    'supplement': {'always': 'diagnose'},
    'propose': {'always': 'critique'},
    'critique': {'always': 'revise'},
    'revise': {'always': 'review'},
    'review': {'always': 'END'},
}


def instance_limit(spec):
    if spec.get('language_version') == '2' and spec.get('family') == FAMILY:
        return 6
    return 5


def validate_graph(spec, stages):
    by_kind = {s.kind: s for s in stages.values()}
    if (set(by_kind) != READS.keys() or len(stages) != len(READS)
            or stages[spec.entry_stage].kind != 'plan'):
        raise ValueError('子问题动态协作需要完整的规划、检索、诊断、补检、局部辩论和审核阶段。')
    for kind, stage in by_kind.items():
        routes = {r.condition: 'END' if r.target == 'END' else stages[r.target].kind for r in stage.routes}
        visits = 2 if kind == 'diagnose' else 1
        if (routes != ROUTES[kind] or {stages[key].kind for key in stage.reads} != set(READS[kind])
                or stage.max_visits != visits or stage.on_limit != 'END' or not stage.share_evidence):
            raise ValueError(f'{stage.stage_id}：请保留子问题动态协作的读取范围、分流出口和访问上限。')

    if by_kind['retrieve'].slot != by_kind['supplement'].slot:
        raise ValueError('初检与局部补检需要共用检索槽位。')
    if len({by_kind[kind].slot for kind in SCOPED_STAGES}) != 1:
        raise ValueError('局部质证的提案、质疑和修订需使用同一专家槽位。')
    coordinator = by_kind['diagnose'].slot
    if spec.slots[coordinator].role == 'answer_validator' and coordinator != by_kind['review'].slot:
        raise ValueError('五实例版本的诊断与审核需要共用审核槽位。')
    for slot in spec.slots.values():
        size = 2 if slot.role == 'expert' else 1
        if slot.minimum != size or slot.maximum != size:
            raise ValueError('子问题动态协作需绑定两位专家，每个其他角色绑定一位实例。')


def templates():
    for separate in (False, True):
        slots = {
            'planner': {'role': 'planner'},
            'retriever': {'role': 'retriever'},
            'experts': {'role': 'expert', 'minimum': 2, 'maximum': 2},
            'reviewer': {'role': 'answer_validator'},
        }
        if separate:
            slots['coordinator'] = {'role': 'lead'}
        binding = dict(plan='planner', retrieve='retriever', supplement='retriever',
                       diagnose='coordinator' if separate else 'reviewer', review='reviewer')
        stages = [
            dict(stage_id=kind, kind=kind, slot=binding.get(kind, 'experts'), reads=reads,
                 max_visits=2 if kind == 'diagnose' else 1,
                 routes=[dict(condition=condition, target=target) for condition, target in ROUTES[kind].items()])
            for kind, reads in READS.items()
        ]
        yield dict(
            template_id=FAMILY + ('_lead' if separate else ''),
            name='子问题动态协作（独立 Lead）' if separate else '子问题动态协作',
            description='实验协议。共享初检后按子问题诊断，缺口定向补检，明确冲突局部辩论。',
            spec=dict(language_version='2', family=FAMILY, slots=slots, entry_stage='plan', stages=stages),
        )
