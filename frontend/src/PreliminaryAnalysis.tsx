import { useState } from 'react'
import { Empty, Select, Table, Tabs, Tag } from 'antd'
import { experimentOptions, label, Metrics, pct, Pending, sourceTitle, targetsFor, useAnalysis, type Metric, type Source, type OnTrace } from './analysisCommon'
import PairedAnalysis from './PairedAnalysis'
import RouteAnalysis from './RouteAnalysis'
import './preliminaryAnalysis.css'

type Domain = { groups: string[]; overall: Record<string, Metric>; subjects: Record<string, Record<string, Metric>> }
const colors = ['#1668ca', '#13877e', '#8359bd', '#c47717']

function DomainAnalysis({source}: {source: Source}) {
  const {data, error} = useAnalysis<Domain>('/analysis/domain?job_id=' + source.id)
  if (!data) return <Pending error={error} />
  const methods = targetsFor(source)
  const rows = data.groups.map(group => ({group, scores: data.subjects[group]}))
  const stats = Object.values(data.overall)
  return <>
    <div className="pa-overview">
      <div><h2>{source.name}</h2><small>{source.model} · {data.groups.length} 个学科 · {source.count} 题 · {methods.length} 种方法</small></div>
      <Tag color="success">完成 {stats.reduce((n, m) => n + m.count, 0)} / {source.count * methods.length} 项</Tag>
    </div>
    <section className="evaluation-panel">
      <h3>分学科准确率</h3>
      <div className="pa-legend">{methods.map((t, i) => <span key={t.value}><i style={{background: colors[i]}} />{t.name}</span>)}</div>
      <div className="pa-bars" role="img" aria-label="各学科方法准确率分组柱状图，详细数值见下表">
        {rows.map(({group, scores}) => <div key={group} className="pa-bar-group">
          <div>{methods.map(({method, name}, i) => <div key={method} className="pa-bar"
            title={label(group) + ' · ' + name + ' ' + pct(scores[method].em)}
            style={{height: pct(scores[method].em), background: colors[i]}}>
            <small>{pct(scores[method].em)}</small></div>)}</div>
          <strong>{label(group)}</strong>
        </div>)}
      </div>
      <p className="evaluation-hint">以末轮固定评分为准，突出显示各学科最高准确率及并列方法。</p>
      <Table size="small" dataSource={rows} rowKey="group" pagination={false} scroll={{x: 610}}
        columns={[{ title: '学科', dataIndex: 'group', render: label },
          ...methods.map(({method, name}) => ({ title: name, render: (_: unknown, row: typeof rows[number]) => {
            const m = row.scores[method]
            const best = m.em === Math.max(...Object.values(row.scores).map(v => v.em ?? -1))
            return <span className={best ? 'pa-best' : ''}>{m.correct}/{m.count} · {pct(m.em)}</span>
          }}))]} />
    </section>
    <section className="evaluation-panel">
      <h3>方法成本比较</h3>
      <p className="evaluation-hint">有效调用共 {stats.reduce((n,m) => n + m.valid_calls, 0)} 次，另有 {stats.reduce((n,m) => n + m.superseded, 0)} 次被替代请求。每题成本只统计有效调用。</p>
      <Metrics mmlu rows={[...rows, {group: '全部学科', scores: data.overall}].flatMap(({group, scores}) =>
        methods.map(t => ({key: group + t.value, group: label(group), name: t.name, metric: scores[t.method]})))} />
    </section>
  </>
}

function Workspace({items, onTrace}: {items: Source[]; onTrace: OnTrace}) {
  const mmlu = items.filter(s => s.kind === 'mmlu')
  const primary = mmlu.find(s => !s.fake && s.selection === 'comparison-100')
  const [id, setId] = useState((primary ?? mmlu[0])?.id)
  const [tab, setTab] = useState('domain')
  const [dataset, setDataset] = useState('mmlu')
  const source = mmlu.find(s => s.id === id)
  const showMmlu = tab === 'domain' || (tab === 'pair' && dataset === 'mmlu')
  return <>
    <Tabs activeKey={tab} onChange={setTab} items={[
      {key: 'domain', label: '预实验一 · 跨领域协作差异'},
      {key: 'pair', label: '预实验二 · 同领域逐题协作差异'},
      {key: 'route', label: '预实验三 · 子问题级动态协作'},
    ]}/>
    {tab !== 'route' && <div className="pa-controls">
      {tab === 'pair' && <Select aria-label="分析数据集" value={dataset} onChange={setDataset} options={[
        {value: 'mmlu', label: 'MMLU-Pro'}, {value: 'hot', label: 'HotpotQA'}]} />}
      {showMmlu && <Select className="pa-wide" aria-label="MMLU-Pro 实验来源" value={id} onChange={setId}
        options={experimentOptions(mmlu.map(s => ({value: s.id, label: (s.fake ? '离线模拟 · ' : '') + sourceTitle(s)})), primary?.id)} />}
    </div>}
    {showMmlu && !source && <Empty description="暂无已完成的 MMLU-Pro 实验" />}
    {tab === 'domain' && source && <DomainAnalysis source={source} />}
    {tab === 'pair' && (!showMmlu || source) && <PairedAnalysis key={showMmlu ? id : 'hot'}
      sources={showMmlu && source ? [source] : items.filter(s => s.kind !== 'mmlu')} mmlu={showMmlu} onTrace={onTrace} />}
    {tab === 'route' && <RouteAnalysis sources={items} onTrace={onTrace} />}
  </>
}

export default function PreliminaryAnalysis({onTrace}: {onTrace: OnTrace}) {
  const {data, error} = useAnalysis<{items: Source[]}>('/analysis/sources')
  return <div className="pre-analysis">{!data ? <Pending error={error} /> : data.items.length
    ? <Workspace items={data.items} onTrace={onTrace} /> : <Empty description="暂无可分析的实验，请先导入历史档案或选择已完成的任务。" />}</div>
}
