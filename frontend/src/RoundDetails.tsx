import { Collapse } from 'antd'
import { Pending, useAnalysis, type Target } from './analysisCommon'

type Round = { prediction?: string; candidates?: (string | null)[]; tie?: boolean }
export type Side = {
  calls: number | null; tokens: number | null; duration: number | null; superseded?: number
  answer: string | null; status: string; scores: {em: number}; run_id?: string; rounds?: Round[] }
export type Question = {id: string; question: string; gold: string; group: string; length: string | null; sides: Side[]}
type Call = { round: number; agent: number; attempt: number; status: string; duration_ms: number | null
  request: unknown; response: {content?: string; usage?: unknown} | null; error?: unknown }

export default function RoundDetails({target, question, side}: {target: Target; question: Question; side: Side}) {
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
