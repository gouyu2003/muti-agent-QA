import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ResultsOverview from './ResultsOverview'
import { Replay } from './OverviewReview'
import { TraceTools } from './ResearchNotes'
import { evaluationRequest } from './evaluationApi'
import { replayUrl } from './overviewTypes'

vi.mock('./evaluationApi',()=>({evaluationRequest:vi.fn()}))
const source='mmlu_'+'1'.repeat(32)
const ref={source,method:'single',qid:'1',repeat:0,attempt:1}
const job={id:source,kind:'mmlu',name:'开发任务',methods:{single:'Single',debate:'Debate'},purpose:'development',dataset:'MMLU-Pro',
  bank:'test',state:'completed',count:2,model:'test',eligible:true,context:'closed_book',done:4,planned:4,failed:0,repeats:1,totals:{},metrics:{}}
const rows=Object.keys(job.methods).map(method=>({source,method,target:source+':'+method,group:'group',cohort:'test',known:true,rank:true,
  values:{accuracy:0.5,tokens:100},coverage:{accuracy:2,tokens:2},config:{questions:'test',repeats:1},best:['accuracy']}))
beforeEach(()=>{
  vi.mocked(evaluationRequest).mockImplementation(async (path,method,body)=>{
    const query=body as {targets:string[];label?:string}
    if(path==='/overview/sources')return {items:[job],warnings:[]}
    if(path.startsWith('/overview/history'))return {items:[job],total:21}
    if(path==='/overview/matrix'&&method==='POST')return {items:rows.filter(r=>query.targets.includes(r.target))}
    if(path==='/overview/costs'&&method==='POST')return {items:query.targets.map((target,i)=>({
      target,eligible:true,dominated_by:i?query.targets.slice(0,1):[],frontier:i===0,recommended:i===0,
    }))}
    if(path==='/overview/config-diff'&&method==='POST')return {items:[
      {field:'model',left:'v1',right:'v2',different:true},
      {field:'count',left:2,right:2,different:false},
    ]}
    if(path==='/overview/diagnostics')return {items:[{...ref,question:'Question',gold:'B',answer:'C',scores:{accuracy:0},labels:['answer_mismatch']}],
      total:1,count:2,completed:2,failed:0,methods:{},counts:{answer_mismatch:1}}
    if(path.includes('/questions/'))return {items:[]}
    if(path.startsWith('/research/annotations'))return {items:[]}
    throw Error(path)
  })
})
afterEach(()=>{cleanup();vi.clearAllMocks()})

it('loads the matrix via POST, filters methods, paginates and drills into labels',async()=>{
  const {container}=render(<ResultsOverview/>)
  await waitFor(()=>expect(container.querySelectorAll('.ov-best')).toHaveLength(2))
  expect(evaluationRequest).not.toHaveBeenCalledWith('/overview/matrix','GET',undefined)
  fireEvent.click(screen.getByTitle('2'))
  await waitFor(()=>expect(evaluationRequest).toHaveBeenCalledWith(expect.stringContaining('offset=20'),'GET',undefined))
  fireEvent.click(screen.getByText('✓ Debate'))
  await waitFor(()=>expect(container.querySelectorAll('.ov-best')).toHaveLength(1))
  fireEvent.click(container.querySelector('.ov-best')!)
  fireEvent.click(await screen.findByText('答案不匹配',{selector:'.ov-diagnostics button span'}, {timeout:5000}))
  await waitFor(()=>expect(evaluationRequest).toHaveBeenCalledWith('/overview/diagnostics','POST',expect.objectContaining({method:'single',label:'answer_mismatch'})))
},15000)

it('opens a stable trace link and stores only its references',async()=>{
  render(<TraceTools refs={[ref]}/>)
  expect(screen.getByText('新标签页打开').closest('a')).toHaveAttribute('href',replayUrl([ref]))
  fireEvent.click(screen.getByText('收藏案例'))
  fireEvent.change(await screen.findByRole('textbox',{name:/研究备注/}),{target:{value:'study'}})
  fireEvent.click(screen.getByRole('button',{name:/保\s*存/}))
  await waitFor(()=>expect(evaluationRequest).toHaveBeenCalledWith('/research/annotations','PUT',{items:[{refs:[ref],note:'study'}]}))
  cleanup()
  render(<Replay refs={[ref]}/>)
  expect(await screen.findByText('Question')).toBeInTheDocument()
  await waitFor(()=>expect(evaluationRequest).toHaveBeenCalledWith('/mmlu-pro/jobs/'+source+'/questions/1/single','GET',undefined))
},15000)

it('opens cost frontier and config diff drawers from the matrix',async()=>{
  const {container}=render(<ResultsOverview/>)
  await waitFor(()=>expect(container.querySelectorAll('.ov-best')).toHaveLength(2))
  expect(screen.getByText('复现方法 · 2 / 2')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'复现方法 · 2 / 2'}))
  expect(screen.queryByText('✓ Debate')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'复现方法 · 2 / 2'}))
  expect(screen.getByText('✓ Debate')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'质量与成本分析'}))
  expect(await screen.findByRole('img',{name:'质量与成本散点图'})).toBeInTheDocument()
  expect(await screen.findByText('前沿')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'Close'}))
  const matrixSection=screen.getByText('跨实验结果对比').closest('section')!
  const checks=matrixSection.querySelectorAll('tr.ant-table-row .ant-checkbox-input')
  fireEvent.click(checks[0])
  fireEvent.click(checks[1])
  const diffBtn=screen.getByRole('button',{name:'配置对比'})
  await waitFor(()=>expect(diffBtn).toBeEnabled())
  fireEvent.click(diffBtn)
  expect(await screen.findByText('v1')).toBeInTheDocument()
  expect(screen.getByText('v2')).toBeInTheDocument()
  expect(screen.queryByText('题数')).not.toBeInTheDocument()
},15000)
