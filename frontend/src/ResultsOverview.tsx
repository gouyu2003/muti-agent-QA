import { useEffect, useState } from 'react'
import { Alert, Button, Checkbox, Collapse, Drawer, Empty, Input, Popover, Progress, Segmented, Select, Space, Table, Tag } from 'antd'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Pending, useAnalysis } from './analysisCommon'
import { EVALUATION_STATUS } from './EvaluationJobWorkspace'
import { Diagnosis } from './OverviewReview'
import { Costs, Diff, Pairs } from './OverviewCompare'
import { Library, NoteButton } from './ResearchNotes'
import { costFields, describe, fields, methodName, number, options, score, translate,
  type Experiment, type Metric, type Note, type Row } from './overviewTypes'
import './overview.css'

type Index=Record<string,Experiment>
type Open=(s:Experiment,method?:string)=>void
type HistoryRow=Experiment & {metrics:Record<string,Metric>}
const distinct=(values:string[])=>[...new Set(values)]
const experimentHref=(s:Experiment)=>{
  const benchmark={job:'tasks',archive:'archives',mmlu:'mmlu-pro',gsm:'gsm8k'}[s.kind]
  return '/evaluations?'+new URLSearchParams({benchmark,[benchmark+'_job']:s.id,...(s.archived?{archived:'1'}:{})})
}
const link=(s:Experiment,text:string)=><a href={experimentHref(s)}>{text}</a>
const groupLabel=(s:Experiment)=>s.dataset+' · '+translate(s.purpose)+' · '+s.count+' 题'+(s.fake?' · 模拟':'')
const context=(s:Experiment)=>[translate(s.context),s.retrieval&&translate(s.retrieval),s.top_k?'K='+s.top_k:''].filter(Boolean).join(' · ')
const config=(row:Row)=><dl className="ov-config">{Object.entries(row.config).map(([key,value])=>
  <div key={key}><dt>{translate(key)}</dt><dd>{describe(value)}</dd></div>)}</dl>

function Matrix({items,sources,open}: {items:Row[];sources:Index;open:Open}){
  const [selected,select]=useState<string[]>([])
  const [dialog,show]=useState('')
  const [hidden,hide]=useState<string[]>(['sp_em','joint_em'])
  const [cross,toggle]=useState(false)
  const [active,activate]=useState('')
  const cohorts=distinct(items.map(r=>r.cohort))
  const current=cohorts.includes(active)?active:cohorts[0]
  const rows=items.filter(r=>r.cohort===current)
  const chosen=selected.flatMap(k=>rows.filter(r=>r.target===k))
  const groups=distinct(rows.map(r=>r.group))
  const name=(r:Row)=>methodName(sources[r.source],r.method)
  const display=(r:Row)=>name(r)+' · 组 '+(groups.indexOf(r.group)+1)+' · '+r.source.slice(0,11)
  const fixed=rows[0]?.values.accuracy!=null
  const metrics=[...(fixed?['accuracy']:['em','f1','sp_em','sp_f1','joint_em','joint_f1']),...costFields]
  const heading=(c:string)=>{
    const row=items.find(r=>r.cohort===c)!
    return groupLabel(sources[row.source])+' · '+String(row.config.questions).slice(0,6)
  }
  const cell=(r:Row,key:string)=>{
    const s=sources[r.source]
    const count=r.coverage[key]??0
    return <><button className={'ov-score '+(r.best.includes(key)?'ov-best':'')} onClick={()=>open(s,r.method)}>
      {score(key,r.values[key])}</button>
      {count<s.count*s.repeats&&<small className="pa-meta">{count}/{s.count*s.repeats} 已报</small>}
      {key==='calls'&&r.superseded>0&&<small className="pa-meta">另有 {r.superseded} 次被替代</small>}</>
  }
  return <section className="evaluation-panel ov-stack">
    <div className="pa-overview"><h3>跨实验结果对比</h3><Segmented value={cross?'跨数据集':'同题对比'}
      options={['同题对比','跨数据集']} onChange={v=>toggle(v==='跨数据集')}/></div>
    {!items.length?<Empty description="没有符合条件的完整成绩，可调整筛选或查看下方历史记录"/>:cross?<>
      <small>每列按题单和条件组独立标优。HotpotQA 显示 Answer F1，闭卷任务显示固定准确率。</small>
      <Table size="small" pagination={false} rowKey={v=>v} scroll={{x:200+cohorts.length*220}}
        dataSource={distinct(items.map(r=>r.method))} columns={[
          {title:'方法',fixed:'start',width:190,render:(_,m)=>name(items.find(r=>r.method===m)!)},
          ...cohorts.map(c=>({title:heading(c),key:c,render:(_:unknown,m:string)=>{
            const matches=items.filter(r=>r.cohort===c&&r.method===m)
            return matches.length?matches.map(r=><div key={r.target}>{cell(r,r.values.accuracy!=null?'accuracy':'f1')}
              <small>{r.source.slice(0,12)} · 组 {r.group.slice(0,5)}</small></div>):'—'
          }}))]}/>
    </>:<>
      <div className="pa-overview">
        <Select aria-label="对比题单" style={{width:360,maxWidth:'100%'}} value={current} onChange={v=>{activate(v);select([])}}
          options={cohorts.map(c=>({value:c,label:heading(c)}))}/>
        <Space wrap>
          <span>已选 {chosen.length}</span>
          <Button disabled={chosen.length!==2} onClick={()=>show('配置对比')}>配置对比</Button>
          <Button disabled={chosen.length!==2} onClick={()=>show('逐题对比')}>逐题对比</Button>
          <Button type="primary" onClick={()=>show('质量与成本分析')}>质量与成本分析</Button>
          <Popover trigger="click" content={<Checkbox.Group className="ov-stack" options={options(metrics)} value={metrics.filter(k=>!hidden.includes(k))}
            onChange={keys=>hide(metrics.filter(k=>!keys.includes(k)))}/>}>
            <Button>指标列</Button></Popover>
        </Space>
      </div>
      {groups.length>1&&<Alert showIcon type="warning" title={'同题包含 '+groups.length+' 组不同实验条件，仅在各组内标优。跨组差异不能单独归因于协作方法。'}/>}
      <Table<Row> key={current} size="small" pagination={false} rowKey="target" dataSource={rows} scroll={{x:1030}}
        rowSelection={{selectedRowKeys:chosen.map(r=>r.target),onChange:keys=>select(keys.map(String))}}
        expandable={{expandedRowRender:config,columnWidth:36}}
        columns={[{title:'方法与实验条件',width:255,render:(_,r)=>{
          const s=sources[r.source]
          return <><Tag color="blue">组 {groups.indexOf(r.group)+1}</Tag>{link(s,name(r))}
            <small className="pa-meta">{s.model} · {s.id.slice(0,12)}</small>
            <small>{context(s)} · {s.repeats} 次重复</small>
            {!r.known&&<small className="pa-meta">条件未完全记录，仅限任务内比较</small>}
            {!r.rank&&<Tag>不参与排名</Tag>}</>
        }},...metrics.filter(k=>!hidden.includes(k)).map(k=>({title:fields[k]+(costFields.includes(k)?' ↓':' ↑'),key:k,
          align:'right' as const,sorter:(a:Row,b:Row)=>(a.values[k]??-1)-(b.values[k]??-1),render:(_:unknown,r:Row)=>cell(r,k)})),
        {title:'失败',dataIndex:'failed',align:'right'}]}/>
      <small>绿色为完整覆盖的组内最优值，支持并列。点击指标查看作答，展开行核对配置。未勾选时成本图展示当前题单的全部可见方法。</small>
      {dialog&&<Drawer open title={dialog+' · '+heading(current)} size="min(1160px,96vw)" onClose={()=>show('')}>
        {dialog==='配置对比'?<Diff rows={chosen} name={display}/>:dialog==='逐题对比'?<Pairs rows={chosen} name={display}/>:
          <Costs rows={chosen.length?chosen:rows} name={display}/>}
      </Drawer>}
    </>}
  </section>
}

function History({ids,notes,open}: {ids:string[];notes:Record<string,Note>;open:Open}){
  const [page,setPage]=useState(1)
  const [order,sort]=useState('')
  const [selected,select]=useState<string[]>([])
  const {data,error}=useAnalysis<{items:HistoryRow[];total:number}>('/overview/history?ids='+ids.join(',')+'&offset='+(page-1)*20+order)
  const grades=(s:HistoryRow)=>Object.entries(s.metrics).filter(([,m])=>m.values[s.primary]!=null)
    .sort(([,a],[,b])=>b.values[s.primary]!-a.values[s.primary]!)
  const grade=(s:HistoryRow,[m,v]:[string,Metric])=><button key={m} className="pa-link" onClick={()=>open(s,m)}>
    {methodName(s,m)} · {fields[s.primary]} {score(s.primary,v.values[s.primary])}</button>
  return <section className="evaluation-panel ov-stack">
    <div className="pa-overview"><h3>历史实验记录 · {ids.length}</h3><NoteButton title={'批量添加标签 · '+selected.length} refs={[]} bulk={selected}/></div>
    {!data?<Pending error={error}/>:<Table<HistoryRow> size="small" rowKey="id" scroll={{x:1310}} dataSource={data.items}
      rowSelection={{selectedRowKeys:selected,preserveSelectedRowKeys:true,onChange:keys=>select(keys.map(String))}}
      expandable={{expandedRowRender:s=><><div className="ov-break">{s.id} · {s.bank} · {s.repeats} 次重复</div>
        <p>{Object.keys(s.methods).map(m=>methodName(s,m)).join(' / ')}</p>
        <Space wrap>{grades(s).map(entry=>grade(s,entry))}</Space><p>{notes[s.id]?.purpose} {notes[s.id]?.note}</p></>}}
      pagination={{pageSize:20,total:data.total,current:page,showSizeChanger:false}}
      onChange={(p,_,sorter,extra)=>{
        setPage(extra.action==='sort'?1:p.current??1)
        if(!Array.isArray(sorter)&&extra.action==='sort')sort(sorter.order?'&order='+sorter.field+'&descending='+(sorter.order==='descend'):'')
      }}
      columns={[
        {title:'实验名称',width:230,sorter:true,dataIndex:'name',render:(_,s)=><>{link(s,s.name)}
          <small className="pa-meta">{s.id.slice(0,14)} · {Object.keys(s.methods).length} 种方法</small>
          {s.archived&&<Tag>已归档</Tag>}{s.fake&&<Tag>模拟</Tag>}
          {[notes[s.id]?.group,...(notes[s.id]?.tags??[])].filter(Boolean).map((v,i)=><Tag key={i}>{v}</Tag>)}</>},
        {title:'数据集与条件',dataIndex:'dataset',width:210,sorter:true,render:(_,s)=><>{groupLabel(s)}<small className="pa-meta">{context(s)}</small></>},
        {title:'模型',dataIndex:'model',width:145},
        {title:'进度',dataIndex:'done',sorter:true,width:135,render:(_,s)=><>{s.done+s.failed} / {s.planned}
          <Progress size="small" showInfo={false} percent={s.planned?100*(s.done+s.failed)/s.planned:0}/><small>完成 {s.done} · 失败 {s.failed}</small></>},
        {title:'主指标 · 展开看全部',width:155,render:(_,s)=>grades(s).length?grade(s,grades(s)[0]):'—'},
        {title:'已知用量',width:130,render:(_,s)=><>{number(s.totals.calls)} 次<small className="pa-meta">{number(s.totals.tokens)} Token</small></>},
        {title:'耗时',render:(_,s)=>s.wall!=null?'运行 '+number(s.wall)+' 秒':s.totals.duration!=null?'累计 '+number(s.totals.duration/1000)+' 秒':'未知'},
        {title:'状态',sorter:true,dataIndex:'state',width:100,render:v=><Tag color={v==='completed'?'success':'default'}>{EVALUATION_STATUS[v]??v}</Tag>},
        {title:'操作',width:120,render:(_,s)=><Space orientation="vertical" size={4}>{link(s,'查看详情')}
          <Button size="small" onClick={()=>open(s)}>错误诊断</Button><NoteButton refs={[{source:s.id}]} title="科研信息"/></Space>},
      ]}/>}
    <small>进度按题目 × 方法 × 重复次数显示。主指标列显示任务内最高成绩及方法。已知总用量包含补跑，累计耗时为各次作答耗时之和。</small>
  </section>
}

export default function ResultsOverview(){
  const [rev,refresh]=useState(0)
  const [filters,setFilters]=useState<Record<string,string>>({})
  const [search,setSearch]=useState('')
  const [extra,toggle]=useState(false)
  const [hidden,hide]=useState<string[]>([])
  const [collapsedGroups,setCollapsedGroups]=useState<string[]>([])
  const [library,setLibrary]=useState(false)
  const [diagnosis,diagnose]=useState<{source:Experiment;initial?:string}>()
  useEffect(()=>{
    const changed=()=>refresh(n=>n+1)
    window.addEventListener('research-changed',changed)
    return ()=>window.removeEventListener('research-changed',changed)
  },[])
  const catalog=useAnalysis<{items:Experiment[];warnings:string[]}>('/overview/sources')
  const notes=useAnalysis<{items:Note[]}>('/research/annotations?rev='+rev)
  const sources=catalog.data?.items??[]
  const index=Object.fromEntries(sources.map(s=>[s.id,s]))
  const metadata=Object.fromEntries((notes.data?.items??[]).filter(n=>n.linked&&!n.refs[0].method).map(n=>[n.refs[0].source,n]))
  const properties=(s:Experiment):Record<string,string>=>({
    dataset:s.dataset,purpose:s.purpose,model:s.model,context:s.context,retrieval:s.retrieval??'',state:s.state,
    group:metadata[s.id]?.group??'',version:metadata[s.id]?.version??''
  })
  const matches=sources.filter(s=>Object.entries(filters).every(([field,value])=>!value||properties(s)[field]===value)&&
    [s.name,s.id,s.bank,...Object.keys(s.methods),...Object.keys(s.methods).map(m=>methodName(s,m)),JSON.stringify(metadata[s.id]??{})]
      .join(' ').toLowerCase().includes(search.trim().toLowerCase()))
  const names=distinct(sources.flatMap(s=>Object.keys(s.methods).map(m=>methodName(s,m))))
  const categoryOf=(n:string)=>{
    if(sources.some(s=>Object.entries(s.methods).some(([m])=>m.startsWith('system_')&&methodName(s,m)===n)))return '已发布系统'
    if(sources.some(s=>(s.kind==='job'||s.kind==='archive')&&Object.keys(s.methods).some(m=>methodName(s,m)===n)))return '标准基线'
    return '复现方法'
  }
  const methodGroups=['标准基线','已发布系统','复现方法'].map(label=>({label,items:names.filter(n=>categoryOf(n)===label)})).filter(g=>g.items.length)
  const methods=(s:Experiment)=>Object.keys(s.methods).filter(m=>!hidden.includes(methodName(s,m)))
  const ids=matches.filter(s=>methods(s).length).map(s=>s.id)
  const targets=matches.filter(s=>s.eligible||extra).flatMap(s=>methods(s).map(m=>s.id+':'+m))
  const targetKey=targets.join(',')
  const matrix=useAnalysis<{items:Row[]}>(catalog.data?'/overview/matrix':undefined,{targets})
  const open:Open=(source,initial)=>diagnose({source,initial})
  const labels:Record<string,string>={dataset:'数据集',purpose:'实验用途',model:'模型',context:'材料来源',retrieval:'检索模式',state:'实验状态',group:'科研分组',version:'方法版本'}
  if(!catalog.data)return <Pending error={catalog.error}/>
  return <div className="pre-analysis ov-root">
    <section className="evaluation-panel ov-stack">
      <div className="pa-overview"><h3>实验筛选 <small>匹配 {ids.length} / {sources.length} 条记录</small></h3>
        <Space wrap><Button type="text" onClick={()=>{setFilters({});setSearch('');hide([]);toggle(false)}}>重置筛选</Button>
          <Button onClick={()=>setLibrary(true)}>科研案例库</Button></Space></div>
      {[...catalog.data.warnings,notes.error].filter(Boolean).map(t=><Alert key={t} type="warning" title={t}/>)}
      <div className="ov-filters">
        <Input placeholder="搜索实验、编号、方法或标签" value={search} allowClear onChange={e=>setSearch(e.target.value)}/>
        {Object.entries(labels).map(([key,label])=><Select key={key} aria-label={label} placeholder={label} allowClear
          value={filters[key]||undefined} onChange={v=>setFilters({...filters,[key]:v})}
          options={options(sources.map(s=>properties(s)[key])).map(o=>key==='state'?{...o,label:EVALUATION_STATUS[o.value]??o.value}:o)}/>)}
      </div>
      <Space wrap>
        <Checkbox checked={extra} onChange={e=>toggle(e.target.checked)}>矩阵包含试跑、模拟、归档及用途未知的完整结果</Checkbox>
        <Button size="small" type="link" onClick={()=>hide([])}>全选方法</Button><Button size="small" type="link" onClick={()=>hide(names)}>清空方法</Button>
      </Space>
      <Collapse ghost size="small" defaultActiveKey={['methods']} items={[{key:'methods',label:'方法与系统 · 已选 '+(names.length-hidden.length)+' 项',
        children:<div className="ov-method-groups">{methodGroups.map(g=>{
          const closed=collapsedGroups.includes(g.label)
          return <div key={g.label} className="ov-method-group">
            <button type="button" className="ov-group-toggle" aria-expanded={!closed}
              onClick={()=>setCollapsedGroups(closed?collapsedGroups.filter(v=>v!==g.label):[...collapsedGroups,g.label])}>
              {closed?<ChevronRight size={14} aria-hidden="true"/>:<ChevronDown size={14} aria-hidden="true"/>}
              <span>{g.label+' · '+g.items.filter(n=>!hidden.includes(n)).length+' / '+g.items.length}</span>
            </button>
            {!closed&&<div className="ov-chips">{g.items.map(n=><button key={n} aria-pressed={!hidden.includes(n)}
              onClick={()=>hide(hidden.includes(n)?hidden.filter(v=>v!==n):[...hidden,n])}>{hidden.includes(n)?'＋ ':'✓ '}{n}</button>)}</div>}
          </div>
        })}</div>} ]}/>
    </section>
    {!matrix.data?<Pending error={matrix.error}/>:<Matrix key={targetKey} items={matrix.data.items} sources={index} open={open}/>}
    <History key={ids.join()+rev} ids={ids} notes={metadata} open={open}/>
    {library&&<Library notes={notes.data?.items??[]} sources={index} close={()=>setLibrary(false)}/>}
    {diagnosis&&<Diagnosis {...diagnosis} close={()=>diagnose(undefined)}/>}
  </div>
}
