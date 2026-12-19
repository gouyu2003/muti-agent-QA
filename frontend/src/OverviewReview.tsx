import { useState } from 'react'
import { Alert, Button, Collapse, Drawer, Empty, Input, Segmented, Select, Space, Table, Tag } from 'antd'
import { errorTypeLabel } from './diagnosticSummary'
import { Pending, pct, useAnalysis } from './analysisCommon'
import EvaluationRunDetail from './EvaluationRunDetail'
import type { StoredRunDetail } from './types'
import { TraceTools, useRecord } from './ResearchNotes'
import { fields, methodName, refFor, score, type Diagnostics, type Experiment, type RecordRow, type Ref } from './overviewTypes'

const diagnosticNames:Record<string,string>={
  route_direct:'直接审核', route_supplement:'局部补检', route_debate:'局部辩论',route_unchanged:'补检未新增充分证据',
  route_improved:'补检后证据改善',route_failed:'分流执行失败', round_changed:'末轮答案发生变化',parse_failure:'答案解析失败',
  runtime_failed:'执行失败',runtime_interrupted:'执行中断', invalid_schema:'格式校验异常',answer_mismatch:'答案不匹配',
  gold_support_not_fully_retrieved:'标准支撑证据未完全检索',correct_answer_support_mismatch:'答案正确但证据不匹配',
  verified_but_answer_mismatch:'审核通过但答案错误', support_covered_answer_mismatch:'证据完整但答案错误',
  unverified_but_answer_match:'未通过审核但答案正确', invalid_or_duplicate_final_reference:'最终引用无效或重复',
  unknown_diagnosis_reference:'诊断引用未知证据', invalid_citation:'引用标识无效',
  retrieval_without_new_evidence:'重复检索无新增证据',request_retry_recovered:'模型请求重试后恢复',
}
const title=(key:string)=>diagnosticNames[key]??errorTypeLabel(key)
const category=(key:string)=>key==='unknown_diagnosis_reference'?0:
  /^(route_|verified_|unverified_|retrieval_without|round_changed)/.test(key)?2:
  /answer|support|reference|evidence/.test(key)?1:0

function Trace({source,row}: {source:string;row:RecordRow}){
  const hot=source.startsWith('archive_')||source.startsWith('eval_')
  const path=hot?(source.startsWith('archive_')?'/archives/':'/jobs/')+source+'/runs/'+encodeURIComponent(row.run??''):
    source.startsWith('mmlu_')?'/mmlu-pro/jobs/'+source+'/questions/'+encodeURIComponent(row.qid)+'/'+encodeURIComponent(row.method):
    '/overview/gsm-trace?'+new URLSearchParams({source,qid:row.qid,method:row.method,repeat:String(row.repeat)})
  const {data,error}=useAnalysis<StoredRunDetail & {items: {round:number;agent:number;status:string;response?:{content:string}}[]}>(path)
  if(!data) return <Pending error={error && (error+(source.startsWith('archive_')?' 请保留原始 CLI 实验目录。':''))}/>
  if(hot)return <EvaluationRunDetail detail={data}/>
  return data.items.length?<Collapse items={data.items.map((c,i)=>({key:i,label:'第 '+(c.round+1)+' 轮 · 智能体 '+(c.agent+1)+' · '+c.status,
    children:<><pre className="pa-question">{c.response?.content}</pre><details><summary>请求、响应与用量</summary>
      <pre className="pa-question">{JSON.stringify(c,null,2)}</pre></details></>}))}/>:<Empty description="未保存调用轨迹"/>
}

function ReplayRecord({record}: {record:Ref}){
  const {data,error}=useRecord(record)
  if(!data)return <Pending error={error}/>
  if(data.items.length!==1)return <Alert type="warning" title="无法唯一定位这次作答，请检查来源和运行标识。"/>
  const r=data.items[0]
  return <section className="evaluation-panel ov-stack">
    <strong>{r.method} · {r.qid} · 重复 {r.repeat+1} · 尝试 {r.attempt}</strong>
    <small>{record.source} {r.run}</small>
    <div className="pa-question">{r.question}</div>
    <p>参考答案 {r.gold??'未提供'}　预测答案 {r.answer||'无答案'}</p>
    <Space wrap>{Object.entries(r.scores).filter(([k])=>fields[k]).map(([k,v])=><Tag key={k}>{fields[k]} {score(k,v)}</Tag>)}</Space>
    {r.rounds?.length?<details><summary>逐轮评分</summary><pre className="pa-question">{JSON.stringify(r.rounds,null,2)}</pre></details>:null}
    <Trace source={record.source} row={r}/>
  </section>
}

export function Replay({refs}: {refs?:Ref[]}){
  let records=refs
  if(!records){
    try {records=JSON.parse(new URLSearchParams(location.search).get('records')||'[]')} catch {records=[]}
  }
  if(!Array.isArray(records)||!records.length||records.length>2||records.some(r=>!r||typeof r.source!=='string'||
    !/^(eval|archive|gsm|mmlu)_[0-9a-f]{32}$/.test(r.source)||typeof r.qid!=='string'||typeof r.method!=='string'))
    return <Alert type="error" title="轨迹链接无效"/>
  return <div className="ov-stack"><TraceTools refs={records}/><div className="ov-replay">
    {records.map((r,i)=><ReplayRecord key={i} record={r}/>)}</div></div>
}

function DiagnosticPanel({s,initial}: {s:Experiment;initial?:string}){
  const [method,setMethod]=useState(initial??'')
  const [label,setLabel]=useState('')
  const [view,setView]=useState('first')
  const [page,setPage]=useState(1)
  const [search,setSearch]=useState('')
  const [selected,select]=useState<Ref[]>()
  const {data,error}=useAnalysis<Diagnostics>('/overview/diagnostics',{source:s.id,method,label,view,search,offset:(page-1)*20})
  const pick=(l:string,m=method)=>{setLabel(l);setMethod(m);setPage(1)}
  return <div className="ov-stack">
    <Space wrap>
      <Select aria-label="诊断方法" style={{minWidth:180}} value={method} onChange={m=>pick('',m)}
        options={[{value:'',label:'全部方法'},...Object.keys(s.methods).map(m=>({value:m,label:methodName(s,m)}))]}/>
      {['job','archive'].includes(s.kind)&&<Segmented value={view} options={[{value:'first',label:'首次尝试'},{value:'retry',label:'仅补跑'},{value:'all',label:'全部尝试'}]}
        onChange={v=>{setView(v);pick('')}}/>}
      <Input.Search placeholder="题号或题目" allowClear onSearch={v=>{setSearch(v);pick('')}}/>
    </Space>
    {!data?<Pending error={error}/>:<>
      {data.warning&&<Alert type="warning" title={data.warning}/>}
      <div className="ov-kpis">{[['作答记录',data.count],['执行完成',data.completed],['执行失败',data.failed],['完成但答错',data.counts.answer_mismatch??0]].map(([k,v])=>
        <div key={k}><small>{k}</small><strong>{v}</strong></div>)}</div>
      <small>每条作答可有多个标签。过程异常可能已恢复，缺少记录的类别不推断为零。点击条形图筛选作答。</small>
      <div className="ov-diagnostics">{['执行与格式','问答质量','协作过程'].map((name,i)=>{
        const rows=Object.entries(data.counts).filter(([k])=>category(k)===i).sort((a,b)=>b[1]-a[1])
        return <section key={i}><h4>{name}</h4>{!rows.length&&<small>无已记录标签</small>}
          {rows.map(([k,v])=><button key={k} aria-pressed={label===k} title={k} onClick={()=>pick(k===label?'':k)}>
            <span>{title(k)}</span><b>{v} · {pct(v/data.count)}</b><i style={{width:100*v/data.count+'%'}}/></button>)}</section>
      })}</div>
      {Object.keys(data.methods).length>1&&<Collapse items={[{key:'m',label:'方法间诊断分布',children:
        <Table size="small" rowKey={k=>k} pagination={false} scroll={{x:650}} dataSource={[...new Set(Object.values(data.methods).flatMap(v=>Object.keys(v)))].filter(k=>k!=='total')}
          columns={[{title:'类别',render:(_,k)=>title(k)},...Object.entries(data.methods).map(([m,c])=>({title:methodName(s,m)+' · '+c.total,
            render:(_:unknown,k:string)=>c[k]?<Button type="link" onClick={()=>pick(k,m)}>{c[k]}</Button>:'—'}))]}/>}]}/>}
      <Space><strong>逐题记录 · {data.total}</strong>{label&&<Tag closable onClose={()=>pick('')}>{title(label)}</Tag>}</Space>
      <Table<RecordRow> size="small" dataSource={data.items} rowKey={r=>JSON.stringify(refFor(s.id,r))} scroll={{x:730}}
        pagination={{current:page,pageSize:20,total:data.total,showSizeChanger:false,onChange:setPage}}
        columns={[{title:'题目与参考答案',width:'40%',render:(_,r)=><><small>{r.qid}</small><div className="pa-question">{r.question}</div><b>{r.gold??'未提供'}</b></>},
          {title:'方法与预测',render:(_,r)=><><strong>{methodName(s,r.method)}</strong> · 第 {r.repeat+1} 次 · 尝试 {r.attempt}<p>{r.answer||'无答案'}</p>
            <small>{r.status} · {fields[s.primary]} {score(s.primary,r.scores[s.primary])}</small><p>{r.labels.map(title).join('、')}</p></>},
          {title:'审阅',width:210,render:(_,r)=><Space wrap><Button size="small" onClick={()=>select([refFor(s.id,r)])}>查看轨迹</Button>
            <TraceTools refs={[refFor(s.id,r)]}/></Space>}]}/>
    </>}
    {selected&&<Drawer open size="large" title="作答轨迹" onClose={()=>select(undefined)}><Replay refs={selected}/></Drawer>}
  </div>
}

export function Diagnosis({source,initial,close}: {source:Experiment;initial?:string;close:()=>void}){
  return <Drawer open size="min(1180px, 96vw)" title={'错误与协作诊断 · '+source.name} onClose={close}>
    <DiagnosticPanel s={source} initial={initial}/>
  </Drawer>
}
export function DiagnoseButton({id}: {id:string}){
  const [open,set]=useState(false)
  const {data,error}=useAnalysis<{items:Experiment[]}>(open?'/overview/sources':undefined)
  const source=data?.items.find(s=>s.id===id)
  return <><Button size="small" onClick={()=>set(true)}>错误诊断</Button>
    {open&&(source?<Diagnosis source={source} close={()=>set(false)}/>:<Drawer open onClose={()=>set(false)}><Pending error={error||(data?'当前来源不可用':'')}/></Drawer>)}</>
}
