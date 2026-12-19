import { useEffect, useState } from 'react'
import { TraceTools } from './ResearchNotes'
import { Alert, Button, Collapse, Empty, Input, Modal, Select, Table, Tag } from 'antd'
import { dynamicJob, leadDebateJob, label, Metrics, pct, Pending, targetsFor, useAnalysis, type Metric, type Source, type OnTrace, type Target } from './analysisCommon'

type Outcome = 'both' | 'left' | 'right' | 'neither'
type Counts = Partial<Record<Outcome, number>>
type Comparison = { metrics: Record<string, Metric>; groups: string[]; counts: Record<string, Counts>; outcomes: Counts; total: number }
type Query = { targets: string[]; repeat: number; group: string; length: string; search: string }
type Round = { prediction?: string; candidates?: (string | null)[]; tie?: boolean }
type Side = { answer: string; status: string; scores: {em: number}; run_id?: string; rounds?: Round[] }
type Question = {id: string; question: string; gold: string; group: string; outcome: Outcome; sides: Side[]}
type Call = { round: number; agent: number; attempt: number; status: string; duration_ms: number | null
  request: unknown; response: {content?: string; usage?: unknown} | null; error?: unknown }
const outcomes: Outcome[] = ['both', 'left', 'right', 'neither']

function RoundDetails({target, question, side}: {target: Target; question: Question; side: Side}) {
  const {data, error} = useAnalysis<{items: Call[]}>('/mmlu-pro/jobs/' + target.source.id + '/questions/' + question.id + '/' + target.method)
  return <div className="pa-detail">
    <pre>{question.question}</pre>
    <p>标准答案 {question.gold} · 最终选择 {side.answer || '无有效答案'}</p>
    {side.rounds?.map((r, i) => <p key={i}>第 {i + 1} 轮 · {r.candidates?.map(v => v ?? '无效').join(' / ')} · {r.tie ? '平票' : r.prediction ?? '无预测'}</p>)}
    {!data ? <Pending error={error} /> : <Collapse items={data.items.map((call, i) => ({
      key: i, label: '第 ' + (call.round + 1) + ' 轮 · 智能体 ' + (call.agent + 1) + ' · 尝试 ' + call.attempt + ' · ' + call.status,
      children: <><pre>{call.response?.content || JSON.stringify(call.error)}</pre>
        <details><summary>查看请求、耗时及用量</summary><pre>{JSON.stringify(call, null, 2)}</pre></details></>,
    }))} />}
  </div>
}

function Answers({pair, query, onTrace}: {pair: Target[]; query: Query & {outcome: string}; onTrace: OnTrace}) {
  const [page, setPage] = useState(1)
  const [chosen, choose] = useState<{target: Target; question: Question; side: Side}>()
  const {data, error} = useAnalysis<{items: Question[]; total: number}>('/analysis/questions', {...query, offset: (page - 1) * 10, limit: 10})
  return <section className="evaluation-panel">
    <h3>逐题对照 {data && <small>共 {data.total} 题</small>}</h3>
    {!data ? <Pending error={error} /> : <Table<Question> rowKey="id" size="small" dataSource={data.items} scroll={{x: 790}}
      pagination={{current: page, pageSize: 10, total: data.total, showSizeChanger: false, onChange: setPage}}
      columns={[
        {title: '题目与标准答案', width: '46%', render: (_, q) => <>
          <small>{label(q.group)} · {q.id}</small>
          <div className="pa-question">{q.question}</div>
          <strong>标准答案 · {q.gold}</strong>
          <div><TraceTools refs={pair.map((t,i)=>({source:t.source.id,qid:q.id,method:t.method,run:q.sides[i].run_id,repeat:query.repeat,attempt:1}))}/></div></>},
        ...pair.map((target, i) => ({ title: target.name, key: target.value, render: (_: unknown, q: Question) => {
          const side = q.sides[i]
          const failed = side.status === 'failed'
          return <><Tag color={side.scores.em ? 'success' : 'error'}>{failed ? '执行失败' : side.scores.em ? '答对' : '答错'}</Tag>
            <p>{side.answer || '无有效答案'}</p>
            <Button size="small" onClick={() => {
              if (target.source.kind === 'mmlu') choose({target, question: q, side})
              else if (side.run_id) onTrace(side.run_id, (target.source.kind === 'archive' ? '/archives/' : '/jobs/') + target.source.id)
            }}>查看轨迹</Button></>
        }})),
      ]} />}
    <Modal open={!!chosen} onCancel={() => choose(undefined)} footer={null} width={820}
      title={chosen && chosen.target.name + ' · 题号 ' + chosen.question.id}>
      {chosen && <RoundDetails {...chosen} />}
    </Modal>
  </section>
}

function initialTargets(options: Target[], mmlu: boolean) {
  if (mmlu) return options
  const base = options.filter(t => t.source.name === 'baseline-dev-001')
  const current = options.find(t => t.source.id === leadDebateJob)?.source
  const dynamic = options.find(t => t.source.id === dynamicJob)
  const defaults = [
    ...base.filter(t => !['lead', 'debate'].includes(t.method)),
    ...options.filter(t => t.source === current && ['lead', 'debate'].includes(t.method)),
    ...(dynamic ? [dynamic] : []),
  ]
  if (defaults.length >= 2) return defaults
  const first = options.find(t => Object.keys(t.source.methods).length >= 2)?.source
  return options.filter(t => t.source === first)
}

function defaultPair(selected: Target[]) {
  const left = selected.find(t => ['single', 'single_rag'].includes(t.method)) ?? selected[0]
  const right = selected.find(t => t !== left && t.method === 'debate') ?? selected.find(t => t !== left)
  return [left?.value, right?.value]
}

function PairResults({selected, pair, query, onTrace, mmlu, setGroup}: {
  selected: Target[]; pair: Target[]; query: Query; onTrace: OnTrace; mmlu: boolean; setGroup: (g: string) => void
}) {
  const {data, error} = useAnalysis<Comparison>('/analysis/compare', query)
  const [outcome, setOutcome] = useState('')
  const titles = {both: '两组都对', left: '仅 ' + pair[0].name + ' 对', right: '仅 ' + pair[1].name + ' 对', neither: '两组都错'}
  if (!data) return <Pending error={error} />
  const groups = Object.entries(data.counts).map(([group, counts]) => ({group, counts}))
  if (!data.total) return <Empty description="没有符合筛选条件的题目" />
  return <>
    {!mmlu && <section className="evaluation-panel">
      <h3>多方法整体对比 <small>共 {data.total} 题</small></h3>
      <p className="evaluation-hint">采用首次作答，失败计零。Token 均值只使用已上报记录。F1 统一按百分比显示。</p>
      <Metrics rows={selected.map(t => ({key: t.value, name: t.name, source: t.source.name + ' · ' + t.source.id.slice(0, 12), metric: data.metrics[t.value]}))} />
    </section>}
    <section className="evaluation-panel">
      <div className="pa-overview"><h3>两种方法逐题对比</h3>
        <Select aria-label="答题结果" value={outcome} onChange={setOutcome} options={[{value: '', label: '全部结果'},
          ...outcomes.map(k => ({value: k, label: titles[k]}))]} /></div>
      <p className="evaluation-hint">点击数量可筛选下方题目。仅一方答对只比较所选两种方法。</p>
      <Table size="small" rowKey="group" scroll={{x: 710}} pagination={false}
        dataSource={groups.length > 1 ? [...groups, {group: '', counts: data.outcomes}] : groups}
        columns={[{title: mmlu ? '学科' : '题型', dataIndex: 'group', render: g => g ? label(g) : '合计'},
          {title: '题数', render: (_, r) => Object.values(r.counts).reduce((a,b) => a+b,0)},
          ...outcomes.map(o => ({title: titles[o], key: o, render: (_: unknown, r: typeof groups[number]) => {
            const count = r.counts[o] ?? 0
            const n = Object.values(r.counts).reduce((a,b) => a+b,0)
            return <button className="pa-link" aria-label={(label(r.group) || '合计') + ' · ' + titles[o] + ' ' + count + ' 题'}
              onClick={() => {setGroup(r.group); setOutcome(o)}}>{count} 题 · {pct(count / n)}</button>
          }}))]} />
    </section>
    <Answers key={JSON.stringify([query, outcome])} query={{...query, outcome}} pair={pair} onTrace={onTrace} />
  </>
}

export default function PairedAnalysis({sources, mmlu, onTrace}: {sources: Source[]; mmlu: boolean; onTrace: OnTrace}) {
  const options = sources.flatMap(targetsFor)
  const [keys, setKeys] = useState(() => initialTargets(options, mmlu).map(t => t.value))
  const selected = keys.flatMap(key => options.filter(t => t.value === key))
  const [pairKeys, setPair] = useState(() => defaultPair(selected))
  const [repeat, setRepeat] = useState(0)
  const [group, setGroup] = useState('')
  const [length, setLength] = useState('')
  const [input, setInput] = useState('')
  const [search, setSearch] = useState('')
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(input.trim()), 250)
    return () => window.clearTimeout(timer)
  }, [input])
  const pair = pairKeys.flatMap(key => selected.filter(t => t.value === key))
  const active = sources.filter(s => selected.some(t => t.source === s))
  const repeats = Math.min(...active.map(s => s.repeats), Infinity)
  const groups = [...new Set(active.flatMap(s => s.groups ?? []))]
  const query = {targets: [...pair.map(t => t.value), ...keys.filter(k => !pairKeys.includes(k))], group, length, repeat, search}
  if (!options.length) return <Empty description="暂无已完成的实验或已导入的档案" />
  if (mmlu && options.length < 2) return <Empty description="请选择至少含两种方法的 MMLU-Pro 任务" />
  return <>
    <section className="evaluation-panel pa-settings">
      {!mmlu && <>
        <div className="pa-overview"><h3>来源与方法</h3>
          <Button type="link" onClick={() => {
            const defaults = initialTargets(options, false)
            setKeys(defaults.map(t => t.value)); setPair(defaultPair(defaults))
            setRepeat(0); setLength(''); setGroup(''); setInput('')
          }}>恢复默认对比</Button>
        </div>
        <Select mode="multiple" allowClear aria-label="来源与方法" placeholder="选择两个或更多方法"
          labelRender={({value, label}) => {
            const t = selected.find(t => t.value === value)
            return t ? t.name + ' · ' + t.source.id.slice(0, 13) : label
          }}
          value={keys} onChange={(values: string[]) => {
            setKeys(values); setRepeat(0); setGroup(''); setLength('')
            if (!pairKeys.every(k => k && values.includes(k))) setPair(defaultPair(values.flatMap(v => options.filter(t => t.value === v))))
          }} options={sources.map(s => ({label: label(s.purpose) + ' · ' + s.name, options: targetsFor(s)}))} />
        {active.length > 1 && <Alert type="warning" showIcon title="跨实验对比使用相同题目。模型、协议版本或执行条件可能不同，差异不能单独归因于某一种方法。" />}
        <div className="pa-sources">{active.map(s => <small key={s.id} title={s.id}>
          {s.id.slice(0, 13)} · {label(s.purpose)} · {s.count} 题 · {s.model ?? '沿用系统模型'} · Top K {s.top_k ?? '—'} · 辩论轮数配置 {s.debate_rounds ?? '—'}
        </small>)}</div>
      </>}
      <div className="pa-controls">
        {['左侧方法','右侧方法'].map((title, i) => <label key={title}>{title}
          <Select aria-label={title} value={pairKeys[i]} onChange={value => {
            const next = [...pairKeys]
            if (value === pairKeys[1-i]) next[1-i] = pairKeys[i]
            next[i] = value
            setPair(next)
          }} options={selected.map(t => ({value: t.value, label: mmlu ? t.name : t.name + ' · ' + t.source.id.slice(0, 12)}))} />
        </label>)}
        {active.length > 0 && repeats > 1 && <label>重复轮次<Select aria-label="重复轮次" value={repeat} onChange={setRepeat}
          options={Array.from({length: repeats}, (_, i) => ({value: i, label: '第 ' + (i + 1) + ' 次'}))} /></label>}
        <label>{mmlu ? '学科' : '题型'}<Select aria-label={mmlu ? '学科' : '题型'} value={group}
          onChange={g => {setGroup(g); if (g === 'comparison') setLength('')}}
          options={[{value: '', label: mmlu ? '全部学科' : '全部题型'}, ...groups.map(g => ({value: g, label: label(g)}))]} /></label>
        <label>题面长度<Select aria-label="题面长度" value={length} disabled={group === 'comparison'} onChange={setLength}
          options={[{value: '', label: '全部长度'}, {value: 'short', label: mmlu ? '较短' : '较短桥接题'}, {value: 'long', label: mmlu ? '较长' : '较长桥接题'}]} /></label>
        <label>题号<Input aria-label="搜索题号" placeholder="输入题号" allowClear value={input} maxLength={200} onChange={e => setInput(e.target.value)} /></label>
      </div>
      <small>{mmlu ? '各学科按题干与选项总词数排序，同词数按数字题号排序。' : '仅桥接题按题干词数排序，同词数按题号字典序排序。'}前一半归入较短组，奇数时向下取整。</small>
    </section>
    {pair.length === 2 ? <PairResults key={JSON.stringify([keys, pairKeys, repeat, length, search])}
      selected={selected} query={query} pair={pair} mmlu={mmlu} setGroup={setGroup} onTrace={onTrace} />
      : <Empty description="请至少选择两个对比对象" />}
  </>
}
