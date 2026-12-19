import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import PreliminaryAnalysis from './PreliminaryAnalysis'
import { evaluationRequest } from './evaluationApi'

vi.mock('./evaluationApi', () => ({evaluationRequest: vi.fn()}))
const sources = [
  {id: 'mmlu_a', kind: 'mmlu', name: '四组对照', methods: {single: 'Single', debate: 'Debate'}, selection: 'comparison-100'},
  {id: 'mmlu_b', kind: 'mmlu', name: '另一份题单', methods: {single: 'Single', debate: 'Debate'}},
  {id: 'archive_a', kind: 'archive', name: 'baseline-dev-001', methods: {single_rag: 'single_rag', pipeline_fixed: 'pipeline_fixed'}},
  {id: 'eval_a', kind: 'job', name: '动态协作', methods: {dynamic: '动态协作'}, dynamic: ['dynamic']},
].map(s => ({dynamic: [], repeats: 1, count: 12, ...s}))
const metric = {count: 12, correct: 6, em: .5, failed: 0, calls: 1, tokens: 100, token_count: 11,
  valid_calls: 12, superseded: 0, duration: 1000}
const pair = {single: metric, debate: metric}
const side = {scores: {em: 1}, answer: 'B', status: 'completed', run_id: 'run1'}

beforeEach(() => {
  vi.mocked(evaluationRequest).mockImplementation(async (path, _, body) => {
    const q = body as {targets: string[]; offset: number; outcome: string}
    if (path === '/analysis/sources') return {items: sources}
    if (path.includes('/domain?')) return {groups: ['law'], subjects: {law: pair}, overall: pair}
    if (path === '/analysis/compare') return {groups: ['law'], counts: {law: {left: 2, both: 10}}, total: 12,
      metrics: Object.fromEntries(q.targets.map(t => [t, metric]))}
    if (path === '/analysis/questions') return {total: q.outcome ? 2 : 12, items: [{id: String(q.offset + 1), group: 'law',
      question: q.outcome || 'Question ' + q.offset, gold: 'B', sides: [side, side]}]}
    if (path.includes('/analysis/subquestions/')) return {count: 1, total: 1, retained: 0, first: {supported: 1},
      last: {supported: 1}, paths: {direct: metric}, transitions: [{before:'supported', after:'supported', count:1, ratio:1}],
      items: [{id: 'q1', question: 'Test route', paths: ['direct'], routes: [], run_id: 'route1'}]}
    if (path.includes('/questions/')) return {items: [{attempt: 1, round: 0, agent: 0, status: 'completed'}]}
    throw Error(path)
  })
})
afterEach(() => {cleanup(); vi.clearAllMocks()})

async function select(name: string, option: string) {
  const control = screen.getByRole('combobox', {name})
  fireEvent.mouseDown(control.closest('.ant-select')!)
  const opt = await screen.findByText(option, {selector: '.ant-select-item-option-content'})
  fireEvent.click(opt)
}

it('shows tied winners, switches source and drills from paired counts into rounds', async () => {
  render(<PreliminaryAnalysis onTrace={vi.fn()} />)
  expect(await screen.findAllByText('6/12 · 50%')).toHaveLength(2)
  await select('MMLU-Pro 实验来源', '另一份题单 · 12 题 · mmlu_b')
  await waitFor(() => expect(evaluationRequest).toHaveBeenCalledWith('/analysis/domain?job_id=mmlu_b','GET',undefined))
  fireEvent.click(screen.getByText(/预实验二/))
  fireEvent.click(await screen.findByRole('button', {name:'法律 · 仅 Single 对 2 题'}))
  expect(await screen.findByText('left')).toBeInTheDocument()
  fireEvent.click(screen.getAllByText('查看轨迹')[0])
  expect(await screen.findByText(/智能体 1/)).toBeInTheDocument()
  expect(evaluationRequest).toHaveBeenCalledWith('/mmlu-pro/jobs/mmlu_b/questions/1/single','GET',undefined)
})

it('links to the correct archive, filters by length and pages through answers', async () => {
  const open = vi.fn()
  render(<PreliminaryAnalysis onTrace={open} />)
  fireEvent.click(await screen.findByText(/预实验二/))
  await select('分析数据集','HotpotQA')
  await screen.findByText('多方法整体对比')
  await select('题面长度','较短桥接题')
  await waitFor(() => expect(evaluationRequest).toHaveBeenCalledWith('/analysis/compare','POST',expect.objectContaining({length:'short'})))
  await screen.findByText('Question 0')
  fireEvent.click(document.querySelector('.ant-pagination-item-2')!)
  await screen.findByText('Question 10')
  fireEvent.click(screen.getAllByText('查看轨迹')[0])
  expect(open).toHaveBeenCalledWith('run1','/archives/archive_a')
})

it('filters by a routing statistic and opens its originating trace', async () => {
  const open = vi.fn()
  render(<PreliminaryAnalysis onTrace={open}/>)
  fireEvent.click(await screen.findByText(/预实验三/))
  fireEvent.click(await screen.findByText('局部辩论题数'))
  expect(screen.queryByText('Test route')).toBeNull()
  fireEvent.click(screen.getByText('直接审核题数'))
  fireEvent.click(screen.getByText('查看原始轨迹'))
  expect(open).toHaveBeenCalledWith('route1','/jobs/eval_a')
})
