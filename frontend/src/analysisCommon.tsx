import { useEffect, useState } from 'react'
import { Alert, Skeleton, Table } from 'antd'
import { evaluationRequest } from './evaluationApi'
import { METHOD_NAMES } from './evaluationLabels'

export type Source = {
  id: string; kind: 'archive' | 'job' | 'mmlu'; name: string; count: number; purpose: string
  methods: Record<string, string>; dynamic: string[]; model?: string; selection?: string
  top_k?: number; debate_rounds?: number; repeats: number; fake?: boolean; groups?: string[]
}
export type OnTrace = (id: string, base: string) => void
export type Target = { value: string; label: string; name: string; method: string; source: Source }
export type Metric = {
  count: number; correct: number; failed: number; em: number | null; f1: number | null
  sp_f1: number | null; joint_f1: number | null; calls: number | null; tokens: number | null
  token_count: number; duration: number | null; valid_calls: number; superseded: number
}
export const names: Record<string, string> = {
  chemistry: '化学', economics: '经济学', law: '法律', philosophy: '哲学', comparison: '比较题', bridge: '桥接题',
  development: '开发集', evaluation: '正式评价集', smoke: '预检', legacy: '历史未标用途',
  supported: '证据充分', missing: '证据缺失', undetermined: '无法确定', conflict: '证据冲突',
  preserve: '保留', supplement: '定向补检', unresolved: '交由最终审核', debate: '局部辩论', defer: '补检后再判断',
}
export const label = (key: string) => names[key] ?? key
export const pct = (n: number | null) => n == null ? '—' : Number((n * 100).toFixed(2)) + '%'
const fixed = (n: number | null) => n == null ? '—' : n.toFixed(2)
export const sourceTitle = (s: Source) => s.name + ' · ' + s.count + ' 题 · ' + s.id.slice(0, 13)
// Only the original development jobs have a verified version label in the experiment report.
export const leadDebateJob = 'eval_fc5fce552cb34606b9fe9e7658be3b2e'
export const dynamicJob = 'eval_6b9eee34574246c6ace3274e46c60a30'

export function experimentOptions(options: {value: string; label: string}[], primary?: string) {
  const main = options.find(o => o.value === primary)
  if (!main) return options
  const hint = '重点实验，组会只需关注这一项'
  return [
    {...main, title: main.label + ' · ' + hint, label: (
      <span className="pa-main-experiment">
        <span>{main.label}</span>
        <span role="img" aria-label={hint} title={hint}>*</span>
      </span>
    )},
    ...options.filter(o => o !== main),
  ]
}

export function targetsFor(source: Source): Target[] {
  return Object.entries(source.methods).map(([method, raw]) => {
    const version = source.name === 'baseline-dev-001' && ['lead', 'debate'].includes(method) ? '旧版 ' :
      source.id === leadDebateJob &&
      ['lead', 'debate'].includes(method) ? '新版 ' : ''
    const name = source.id === dynamicJob && source.dynamic.includes(method) ? '子问题动态协作' : version + (METHOD_NAMES[raw] ?? raw)
    return { source, method, value: source.id + ':' + method, name, label: name + ' · ' + sourceTitle(source) }
  })
}

// Key results by the complete request so changing a selector never shows stale answers.
export function useAnalysis<T>(path?: string, body?: object): { data?: T; error?: string } {
  const payload = JSON.stringify(body)
  const key = path + ':' + payload
  const [result, setResult] = useState<{key: string; data?: T; error?: string}>()
  useEffect(() => {
    if (!path) return
    let current = true
    evaluationRequest<T>(path, payload ? 'POST' : 'GET', payload ? JSON.parse(payload) : undefined)
      .then(data => { if (current) setResult({key, data}) })
      .catch(e => { if (current) setResult({key, error: String(e instanceof Error ? e.message : e)}) })
    return () => { current = false }
  }, [path, key, payload])
  return result?.key === key ? result : {}
}

export function Pending({error}: {error?: string}) {
  return error ? <Alert showIcon type="warning" title={error} /> : <Skeleton active paragraph={{rows: 3}} />
}

export type MetricRow = { key: string; name: string; metric: Metric; group?: string; source?: string }
export function Metrics({rows, mmlu = false, onSelect}: {
  rows: MetricRow[]; mmlu?: boolean; onSelect?: (key: string) => void
}) {
  return <Table<MetricRow> size="small" pagination={false} dataSource={rows} scroll={{x: mmlu ? 810 : 970}}
    columns={[
      ...(rows.some(r => r.group) ? [{title: '学科', dataIndex: 'group'}] : []),
      {title: onSelect ? '执行路径' : '方法', render: (_, r) => onSelect
        ? <button className="pa-link" onClick={() => onSelect(r.key)}>{r.name}</button>
        : <>{r.name}{r.source && <small className="pa-meta">{r.source}</small>}</>},
      {title: '题数', render: (_, r) => r.metric.count},
      {title: mmlu ? '准确率' : 'EM', render: (_, r) => pct(r.metric.em)},
      ...(!mmlu ? (['f1', 'sp_f1', 'joint_f1'] as const).map((field, i) => ({
        title: ['Answer F1', 'SP F1', 'Joint F1'][i], render: (_: unknown, r: MetricRow) => pct(r.metric[field]),
      })) : []),
      {title: '调用/题', render: (_, r) => fixed(r.metric.calls)},
      {title: 'Token/题', render: (_, {metric: m}) => <>{fixed(m.tokens)}
        {m.token_count !== m.count && <small className="pa-meta">已上报 {m.token_count}/{m.count}</small>}</>},
      {title: '秒/题', render: (_, r) => fixed(r.metric.duration == null ? null : r.metric.duration / 1000)},
      ...(mmlu ? [{title: '有效调用', render: (_: unknown, r: MetricRow) => r.metric.valid_calls},
        {title: '被替代请求', render: (_: unknown, r: MetricRow) => r.metric.superseded}] :
        [{title: '失败', render: (_: unknown, r: MetricRow) => r.metric.failed}]),
    ]} />
}
