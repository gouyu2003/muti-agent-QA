import { useState } from 'react'
import { Alert, Button, Checkbox, Collapse, Drawer, Empty, Input, Modal, Popconfirm, Select, Space, Table, Tag, message } from 'antd'
import { evaluationRequest } from './evaluationApi'
import { Pending, useAnalysis } from './analysisCommon'
import { methodName, notifyNotes, options, replayUrl, sameRefs, type Experiment, type Note, type Ref } from './overviewTypes'

const groups = ['预实验','主实验','消融实验','参数敏感性实验']
const cases = ['单智能体正确、多智能体错误','单智能体错误、多智能体正确','不同协作方法结果不同','局部补检成功',
  '补检后仍然错误','证据充分但答案错误','高成本低收益','论文典型案例']
const tags = ['基线','等预算','论文主表','待复核']
const path = '/research/annotations'
function clean(note:Note) {
  const {linked, ...data} = note
  return data
}

function Form({initial, existing, close, bulk}: {initial:Note; existing:Note[]; close:()=>void; bulk?:string[]}) {
  const [note,set] = useState(initial)
  const [error,fail] = useState('')
  const [busy,setBusy] = useState(false)
  const isCase = !!initial.refs[0]?.method
  const update = (patch:Partial<Note>)=>set({...note,...patch})
  async function save() {
    setBusy(true)
    try {
      const items = bulk ? bulk.map(source=>{
        const old = existing.find(n=>sameRefs(n.refs,[{source}])) ?? {refs:[{source}]}
        return {...clean(old),tags:[...new Set([...(old.tags??[]),...(note.tags??[])])]}
      }) : [clean(note)]
      await evaluationRequest(path,'PUT',{items})
      notifyNotes()
      message.success(isCase?'案例已保存':'科研信息已保存')
      close()
    } catch(e) {fail(String(e)); setBusy(false)}
  }
  return <Modal open title={bulk?'批量添加标签':isCase?'收藏与案例备注':'实验科研信息'} onCancel={close}
    onOk={()=>void save()} okText="保存" cancelText="取消" confirmLoading={busy}>
    <div className="ov-form">
      {!bulk && <>
        <label>{isCase?'案例分类':'科研分组'}<Select mode="tags" aria-label="科研分类" value={note.group?[note.group]:[]}
          placeholder="选择或输入自定义分类" options={options([...(isCase?cases:groups),...existing.filter(n=>!!n.refs[0].method===isCase).map(n=>n.group||'')])}
          onChange={a=>update({group:a.at(-1)??''})}/></label>
        {!isCase && <><label>研究方法<Input value={note.algorithm} onChange={e=>update({algorithm:e.target.value})}/></label>
          <label>方法版本<Input value={note.version} onChange={e=>update({version:e.target.value})}/></label>
          <label>实验目的<Input.TextArea rows={2} value={note.purpose} onChange={e=>update({purpose:e.target.value})}/></label></>}
      </>}
      <label>标签<Select mode="tags" aria-label="科研标签" value={note.tags??[]} onChange={tags=>update({tags})}
        options={options([...tags,...existing.flatMap(n=>n.tags??[])])} placeholder="可输入多个标签"/></label>
      {!bulk && <label>研究备注<Input.TextArea maxLength={10000} showCount rows={4} value={note.note} onChange={e=>update({note:e.target.value})}/></label>}
      {error && <Alert type="error" title={error}/>}
    </div>
  </Modal>
}

function Editor({refs,close,bulk}: {refs:Ref[];close:()=>void;bulk?:string[]}) {
  const {data,error} = useAnalysis<{items:Note[]}>(path)
  if(!data) return <Modal open footer={null} onCancel={close}><Pending error={error}/></Modal>
  const initial = data.items.find(n=>sameRefs(refs,n.refs)) ?? {refs}
  return <Form initial={initial} existing={data.items} close={close} bulk={bulk}/>
}

export function NoteButton({refs,bulk,title}: {refs:Ref[];bulk?:string[];title?:string}) {
  const [edit,set] = useState(false)
  return <><Button size="small" disabled={bulk?.length===0} onClick={()=>set(true)}>{title??'收藏案例'}</Button>
    {edit&&<Editor refs={refs} bulk={bulk} close={()=>set(false)}/>}</>
}

export function TraceTools({refs}: {refs:Ref[]}) {
  const href=replayUrl(refs)
  const [copy,setCopy]=useState(false)
  return <Space size={6} wrap>
    <Button size="small" href={href} target="_blank" rel="noopener">新标签页打开</Button>
    <Button size="small" onClick={async()=>{
      try { await navigator.clipboard.writeText(new URL(href,location.origin).href); message.success('轨迹链接已复制') }
      catch { setCopy(true) }
    }}>复制轨迹链接</Button>
    <NoteButton refs={refs} title={refs.length>1?'收藏对照':'收藏案例'}/>
    {copy&&<Modal open title="复制轨迹链接" footer={null} onCancel={()=>setCopy(false)}>
      <Input readOnly value={new URL(href,location.origin).href} onFocus={e=>e.target.select()}/></Modal>}
  </Space>
}

type Preview = {added:number;duplicate:number;conflict:number;unmatched:number}
function Transfer(){
  const [preview,set]=useState<{data:unknown;counts:Preview}>()
  const [overwrite,toggle]=useState(false)
  const [error,fail]=useState('')
  const [busy,setBusy]=useState(false)
  async function load(file?:File){
    if(!file && !preview) return
    setBusy(true); fail('')
    try {
      const data=file?JSON.parse(await file.text()):preview?.data
      if(data?.schema_version!==1) throw new Error('请选择版本 1 的科研信息 JSON 文件。')
      const counts=await evaluationRequest<Preview>('/research/import','POST',{data,preview:!!file,overwrite})
      if(file){set({data,counts});toggle(false)}
      else {set(undefined);notifyNotes();message.success('已合并科研信息')}
    } catch(e){fail(String(e))} finally {setBusy(false)}
  }
  return <div>
    <Space wrap><Button href="/api/v1/evaluations/research/export">导出科研信息</Button>
      <label>导入科研信息 <input disabled={busy} type="file" accept=".json" onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)void load(f)}}/></label>
    </Space>
    {preview&&<Modal open title="确认合并科研信息" okText="导入" cancelText="取消" onCancel={()=>set(undefined)} confirmLoading={busy} onOk={()=>void load()}>
      <p>新增 {preview.counts.added} · 重复 {preview.counts.duplicate} · 冲突 {preview.counts.conflict} · 其中待关联 {preview.counts.unmatched}</p>
      <Checkbox checked={overwrite} onChange={e=>toggle(e.target.checked)}>冲突时用导入内容覆盖本地记录</Checkbox>
      {error&&<Alert title={error} type="error"/>}
    </Modal>}
    {!preview&&error&&<Alert title={error} type="error"/>}
  </div>
}

export function Library({notes,sources,close}: {notes:Note[];sources:Record<string,Experiment>;close:()=>void}){
  const [search,set]=useState('')
  const [group,filter]=useState<string>()
  const [all,toggle]=useState(false)
  const name=(n:Note)=>n.refs.map(r=>{
    const s=sources[r.source]
    return (s?s.name:r.source)+(r.method?' · '+(s?methodName(s,r.method):r.method)+' · '+r.qid:'')
  }).join(' ↔ ')
  const rows=notes.filter(n=>(all||n.refs[0].method||!n.linked)&&(!group||n.group===group)&&
    (name(n)+JSON.stringify(n)).toLowerCase().includes(search.toLowerCase()))
  return <Drawer open size="large" title="科研案例库" onClose={close}>
    <div className="ov-stack">
      <Transfer/>
      <p>导出仅包含科研信息及来源标识。另一台电脑需保留对应实验与原始轨迹。</p>
      <Space wrap><Input.Search placeholder="搜索案例、题号、标签或备注" allowClear onChange={e=>set(e.target.value)}/>
        <Select style={{width:180}} placeholder="全部分类" allowClear options={options(notes.map(n=>n.group??''))} onChange={filter}/>
        <Checkbox checked={all} onChange={e=>toggle(e.target.checked)}>包含实验备注</Checkbox></Space>
      <Table<Note> size="small" rowKey="id" dataSource={rows} locale={{emptyText:<Empty description="暂无符合条件的案例"/>}}
        expandable={{expandedRowRender:n=><><p>{n.purpose}</p><p className="pa-question">{n.note||'暂无备注'}</p>
          {n.linked&&n.refs[0].method&&n.refs.map((ref,i)=><CaseAnswer key={i} record={ref}/>)}</>}}
        columns={[{title:'实验与作答',render:(_,n)=><>{name(n)}{!n.linked&&<Tag color="warning">待关联</Tag>}<small className="pa-meta">{n.algorithm} {n.version}</small></>},
          {title:'分组与标签',render:(_,n)=><>{n.group} {n.tags?.map(t=><Tag key={t}>{t}</Tag>)}</>},
          {title:'操作',render:(_,n)=><Space wrap>{n.linked&&<>{n.refs[0].method&&<a href={replayUrl(n.refs)} target="_blank" rel="noopener">打开轨迹</a>}
            <NoteButton title="编辑" refs={n.refs}/></>}
            <Popconfirm title="移除这条科研记录？" onConfirm={async()=>{
              try {await evaluationRequest(path+'/'+n.id,'DELETE');notifyNotes()} catch(e){message.error(String(e))}
            }}><Button size="small">移除</Button></Popconfirm></Space>} ]}/>
    </div>
  </Drawer>
}

export function useRecord(ref:Ref){
  return useAnalysis<{items:import('./overviewTypes').RecordRow[]}>('/overview/diagnostics',{
    source:ref.source,method:ref.method,qid:ref.qid,repeat:ref.repeat,attempt:ref.attempt,run:ref.run??'',view:'all',limit:2
  })
}
function CaseAnswer({record}: {record:Ref}){
  const {data,error}=useRecord(record)
  const r=data?.items[0]
  return !data?<Pending error={error}/>:!r?<p>作答记录已失效</p>:<div>
    <p>{r.question}</p><p>参考答案 {r.gold} · 预测 {r.answer || '无答案'}</p>
    {r.evidence!=null&&<Collapse items={[{key:'e',label:'预测支持句',children:JSON.stringify(r.evidence)}]}/>}
  </div>
}
