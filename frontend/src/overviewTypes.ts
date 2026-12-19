import { METHOD_NAMES } from './evaluationLabels'
import { dynamicJob, leadDebateJob, pct } from './analysisCommon'

export type Values = Record<string, number | null>
export type Metric = { values: Values; coverage: Record<string, number>; failed: number; superseded: number }
export type Experiment = {
  id: string; kind: 'archive' | 'job' | 'gsm' | 'mmlu'; name: string; dataset: string; bank: string; count: number
  methods: Record<string, string>; context: string; retrieval?: string; model: string; purpose: string; state: string
  repeats: number; top_k?: number; questions: string; archived: boolean; fake: boolean; eligible: boolean
  done: number; planned: number; failed: number; primary: string; wall: number | null; totals: Values
}
export type Row = Metric & {
  target: string; source: string; method: string; config: Record<string, unknown>; cohort: string; group: string
  known: boolean; rank: boolean; best: string[]
}
export type Ref = {source: string; method?: string; qid?: string; run?: string | null; repeat?: number; attempt?: number; fingerprint?: string}
export type RecordRow = Required<Omit<Ref, 'source' | 'fingerprint'>> & {
  question: string; gold: string; answer?: string; scores: Values; status: string; evidence?: unknown; labels: string[]; rounds?: unknown[]
}
export type Note = {
  id?: string; refs: Ref[]; group?: string; algorithm?: string; version?: string; purpose?: string; note?: string; tags?: string[]; linked?: boolean
}
export type Diagnostics = {items: RecordRow[]; total: number; count: number; failed: number; completed: number
  methods: Record<string, Record<string, number>>; counts: Record<string, number>; warning?: string}
export const fields: Record<string,string> = {
  em:'EM', f1:'Answer F1', sp_f1:'SP F1', joint_f1:'Joint F1', sp_em:'SP EM', joint_em:'Joint EM', accuracy:'准确率',
  calls:'调用/题', tokens:'Token/题', duration:'秒/题', dataset:'数据集', bank:'题库', purpose:'用途', count:'题数',
  questions:'题单内容指纹', repeats:'重复次数', context:'材料来源', retrieval:'检索模式', top_k:'Top-K', model:'模型',
  temperature:'温度', max_tokens:'输出上限', output_retries:'输出重试', execution:'执行方式', limits:'资源限制',
  retrieval_retries:'检索重试', plan_retries:'规划重试', code:'代码版本指纹', prompts:'提示模板指纹', manifest:'清单指纹',
  scoring:'评分 / 实现版本', version:'系统版本', protocol:'协作协议', agents:'智能体 / 专家数', sources:'知识源指纹',
  rounds:'协作轮数', seed:'种子', method_hash:'方法指纹', agent_prompts:'智能体提示词指纹', question_context:'题目自带材料', closed_book:'闭卷',
  system_sources:'系统知识源', bm25:'BM25', hybrid:'混合检索', embedding:'向量检索', parallel:'并行', sequential:'顺序',
  smoke:'试跑', development:'开发实验', evaluation:'正式评价', legacy:'历史未标用途',
}
export const translate = (value?: string) => value ? fields[value] ?? value : '未记录'
export const describe = (v: unknown) => v == null ? '未记录' : typeof v === 'string' ? translate(v) : JSON.stringify(v)
export const costFields = ['calls','tokens','duration']
export const number = (n?:number|null) => n == null ? '—' : n.toLocaleString('zh-CN',{maximumFractionDigits:2})
export const score = (k:string,v?:number|null) => costFields.includes(k) ?
  number(k === 'duration' && v != null ? v/1000 : v) : pct(v ?? null)
export const methodName = (source: Experiment, method:string) => {
  const name = source.methods[method]
  const prefix = !['lead','debate'].includes(method) ? '' : source.id === leadDebateJob ? '新版 ' :
    source.name === 'baseline-dev-001' ? '旧版 ' : ''
  return source.id === dynamicJob ? '子问题动态协作' : prefix + (METHOD_NAMES[name] ?? name ?? method)
}
export const refFor = (source:string,r:RecordRow):Ref => ({
  source, qid:r.qid, method:r.method, repeat:r.repeat, attempt:r.attempt, run:r.run
})
export const replayUrl = (refs:Ref[]) => '/evaluations?' + new URLSearchParams({benchmark:'replay', records:JSON.stringify(refs)})
export const sameRefs = (left:Ref[],right:Ref[]) => left.length===right.length && left.every(a=>right.some(b=>
  a.source===b.source && (a.method||'')===(b.method||'') && (a.qid||'')===(b.qid||'') &&
  (a.run||'')===(b.run||'') && (a.attempt??1)===(b.attempt??1) && (a.repeat??0)===(b.repeat??0)))
export const options = (values:string[]) => [...new Set(values.filter(Boolean))].map(value=>({value,label:translate(value)}))
export const notifyNotes = () => window.dispatchEvent(new Event('research-changed'))
