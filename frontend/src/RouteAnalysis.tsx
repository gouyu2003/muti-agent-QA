import { useState } from 'react'
import { TraceTools } from './ResearchNotes'
import { Button, Empty, Select, Table, Tag } from 'antd'
import { dynamicJob, experimentOptions, label, Metrics, pct, Pending, targetsFor, useAnalysis, type Metric, type Source, type OnTrace, type Target } from './analysisCommon'

type Route = {
  id: string; before: string; after: string; retained: boolean
  steps: { question: string; answer?: string; status: string; reason: string; next_action: string; query?: string }[]
}
type Item = { id: string; run_id: string; question: string; paths: string[]; routes: Route[]; answer: string; gold: string }
type Transition = {before: string; after: string; count: number; ratio: number}
type Report = {
  count: number; total: number; retained: number; first: Record<string, number>; last: Record<string, number>
  paths: Record<string, Metric>; items: Item[]; transitions: Transition[]
}
const paths: Record<string, string> = {direct: '直接审核', supplement: '局部补检', improved: '补检后新增充分证据',
  unchanged: '补检后未新增充分证据', debate: '局部辩论', failed: '执行失败'}
const states = ['supported', 'missing', 'undetermined', 'conflict']

function RouteReport({target, repeat, onTrace}: {target: Target; repeat: number; onTrace: OnTrace}) {
  const {data, error} = useAnalysis<Report>('/analysis/subquestions/' + target.source.id +
    '?method=' + encodeURIComponent(target.method) + '&repeat=' + repeat)
  const [filter, setFilter] = useState<{name: string; test: (item: Item) => boolean; match?: (route: Route) => boolean}>()
  if (!data) return <Pending error={error} />
  const showPath = (key: string) => setFilter({name: paths[key], test: item => item.paths.includes(key)})
  const showRoute = (name: string, match: (r: Route) => boolean) => setFilter({name, match, test: item => item.routes.some(match)})
  const pathRows = Object.entries(paths).filter(([k]) => data.paths[k])
    .map(([key,name]) => ({key, name, metric: data.paths[key]}))
  const cards = [
    {name: '实验题目', n: data.count, select: () => setFilter(undefined)},
    {name: '子问题总数', n: data.total, select: () => showRoute('全部子问题', () => true)},
    {name: '直接审核题数', n: data.paths.direct?.count ?? 0, select: () => showPath('direct')},
    {name: '局部补检题数', n: data.paths.supplement?.count ?? 0, select: () => showPath('supplement')},
    {name: '补检中保留的子问题', n: data.retained, select: () => showRoute('补检中保留的子问题', r => r.retained)},
    {name: '局部辩论题数', n: data.paths.debate?.count ?? 0, select: () => showPath('debate')},
  ]
  const items = filter ? data.items.filter(filter.test) : data.items
  const matched = filter?.match && items.flatMap(r => r.routes).filter(filter.match).length
  const transitionName = (t: Transition) => label(t.before) + ' → ' + label(t.after)
  function choose(t: Transition) {
    showRoute(transitionName(t), r => r.before === t.before && r.after === t.after)
  }
  return <>
    <div className="pa-cards">{cards.map(c => <button key={c.name} onClick={c.select}>
      <span>{c.name}</span><strong>{c.n}</strong></button>)}</div>
    {filter && <div className="pa-filter">
      <Tag closable onClose={() => setFilter(undefined)}>{filter.name}</Tag>
      <a href="#route-matches">查看 {items.length} 道题{matched !== undefined && '中的 ' + matched + ' 个匹配子问题'}</a>
    </div>}
    <section className="evaluation-panel">
      <h3>子问题分流与状态迁移</h3>
      <p className="evaluation-hint">按运行编号和子问题编号关联首轮与末轮诊断。点击节点或迁移数量可筛选下方题目。</p>
      <div className="pa-flow" aria-label="子问题分流图">
        <strong>首轮诊断 · {data.total} 个子问题</strong>
        <div className="pa-branches">{states.map((state, i) => <div key={state}>
          <button onClick={() => showRoute('首轮 · ' + label(state), r => r.before === state)}>
            {label(state)} <b>{data.first[state] ?? 0}</b></button>
          <span>↓</span>
          <small>{['保留已有结论','检查补检结果','交由审核','检查局部辩论'][i]}</small>
          {data.transitions.filter(t => t.before === state).map(t => <button className="pa-link" key={t.after}
            onClick={() => choose(t)}>→ {label(t.after)} {t.count}</button>)}
        </div>)}</div>
        <div className="pa-final">末轮诊断 {states.map(s => <button key={s} onClick={() =>
          showRoute('末轮 · ' + label(s), r => r.after === s)}>{label(s)} <b>{data.last[s] ?? 0}</b></button>)}</div>
      </div>
      <Table<Transition> rowKey={r => r.before + r.after} size="small" dataSource={data.transitions} pagination={false}
        columns={[{title: '首轮状态', dataIndex: 'before', render: label}, {title: '末轮状态', dataIndex: 'after', render: label},
          {title: '迁移数量', render: (_, t) => <button className="pa-link" onClick={() => choose(t)}>{t.count}</button>},
          {title: '占该首轮状态', render: (_, t) => pct(t.ratio)}]} />
    </section>
    <section className="evaluation-panel">
      <h3>执行路径与效果</h3>
      <p className="evaluation-hint">新增充分证据指至少一个需补检的子问题转为证据充分。补检细分组与局部补检总组重叠，不能相加。</p>
      <Metrics rows={pathRows} onSelect={showPath} />
    </section>
    <section className="evaluation-panel" id="route-matches">
      <div className="pa-overview"><h3>逐题分流详情 · {items.length} 题{matched !== undefined && ' · 匹配 ' + matched + ' 个子问题'}</h3>
        {filter && <Tag closable onClose={() => setFilter(undefined)}>{filter.name}</Tag>}</div>
      <Table<Item> key={filter?.name} rowKey="run_id" size="small" dataSource={items} scroll={{x: 670}}
        pagination={{pageSize: 10, showSizeChanger: false}}
        expandable={{expandedRowRender: item => <div className="pa-detail">
          <p>标准答案 · {item.gold}　模型答案 · {item.answer || '无有效答案'}</p>
          {item.routes.map(r => <article key={r.id}>{filter?.match?.(r) && <Tag color="blue">匹配</Tag>}<strong>{r.id} · {r.steps[0].question}</strong>
            {r.steps.map((step, i) => <div key={i}><p><Tag>第 {i + 1} 轮</Tag>{label(step.status)} → {label(step.next_action)}</p>
              <p>{step.reason}</p>{step.query && <p>检索词 · {step.query}</p>}{step.answer && <p>子问题答案 · {step.answer}</p>}</div>)}</article>)}
        </div>}}
        columns={[{title: '题目', width: '52%', render: (_, r) => <><small>{r.id}</small><div>{r.question}</div></>},
          {title: '执行路径', render: (_, r) => r.paths.map(p => paths[p]).join(' · ')},
          {title: '子问题', render: (_, r) => r.routes.length},
          {title: '追溯', render: (_, r) => <><Button size="small" onClick={() => onTrace(r.run_id, '/jobs/' + target.source.id)}>查看原始轨迹</Button>
            <TraceTools refs={[{source:target.source.id,qid:r.id,method:target.method,run:r.run_id,repeat,attempt:1}]}/></>}]}/>
    </section>
  </>
}

export default function RouteAnalysis({sources, onTrace}: {sources: Source[]; onTrace: OnTrace}) {
  const options = sources.flatMap(s => targetsFor(s).filter(t => s.dynamic.includes(t.method)))
  const primary = options.find(t => t.source.id === dynamicJob)
  const [key, select] = useState((primary ?? options[0])?.value)
  const [repeat, setRepeat] = useState(0)
  const target = options.find(t => t.value === key)
  if (!target) return <Empty description="暂无已完成的子问题动态协作任务" />
  return <>
    <div className="pa-controls">
      <Select className="pa-wide" aria-label="动态协作来源" value={key}
        options={experimentOptions(options.map(t => ({
          value: t.value, label: t.source.name + ' · ' + t.source.methods[t.method] + ' · ' + t.source.id.slice(0, 13),
        })), primary?.value)}
        onChange={value => {select(value); setRepeat(0)}} />
      {target.source.repeats > 1 && <Select aria-label="重复轮次" value={repeat} onChange={setRepeat}
        options={Array.from({length: target.source.repeats}, (_,i) => ({value: i, label: '第 ' + (i + 1) + ' 次'}))} />}
    </div>
    <RouteReport key={key + repeat} target={target} repeat={repeat} onTrace={onTrace} />
  </>
}
