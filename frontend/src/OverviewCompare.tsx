import { useState } from 'react'
import { Alert, Button, Checkbox, InputNumber, Select, Space, Table, Tag } from 'antd'
import { Pending, useAnalysis } from './analysisCommon'
import { TraceTools } from './ResearchNotes'
import { costFields, describe, fields, number, options, refFor, score, type RecordRow, type Row } from './overviewTypes'

type Props={rows:Row[];name:(r:Row)=>string}
type FieldDiff = {field:string;left:unknown;right:unknown;different:boolean}
export function Diff({rows,name}:Props){
  const [only,toggle]=useState(true)
  const {data,error}=useAnalysis<{items:FieldDiff[]}>('/overview/config-diff',{targets:rows.map(r=>r.target)})
  return <div className="ov-stack">
    <Checkbox checked={only} onChange={e=>toggle(e.target.checked)}>只看差异</Checkbox>
    {!data?<Pending error={error}/>:<Table<FieldDiff> size="small" rowKey="field" pagination={false}
      rowClassName={r=>r.different?'ov-different':''} dataSource={data.items.filter(r=>!only||r.different)}
      columns={[{title:'实验条件',width:155,render:(_,r)=>fields[r.field]??r.field},...rows.map((r,i)=>({
        title:name(r),render:(_:unknown,d:FieldDiff)=><span className="ov-break">{describe(i?d.right:d.left)}</span>
      }))]}/>}
  </div>
}

type Point={target:string;eligible:boolean;dominated_by:string[];frontier:boolean;recommended:boolean}
const colors=['#0066cc','#00816c','#9a4abd','#be6608','#327994','#d2425c']
export function Costs({rows,name}:Props){
  const [x,setX]=useState('tokens')
  const [y,setY]=useState(rows[0].values.accuracy!=null?'accuracy':'f1')
  const [budget,setBudget]=useState<number|null>(null)
  const [base,setBase]=useState(rows[0].target)
  const [hide,setHide]=useState<string[]>([])
  const [group,setGroup]=useState('')
  const groups=[...new Set(rows.map(r=>r.group))]
  const visible=rows.filter(r=>!hide.includes(r.target)&&(!group||r.group===group))
  const ref=visible.find(r=>r.target===base)??visible[0]
  const {data,error}=useAnalysis<{items:Point[]}>('/overview/costs',{targets:visible.map(r=>r.target),quality:y,cost:x,
    budget:budget==null?null:budget*(x==='duration'?1000:1)})
  const points=Object.fromEntries((data?.items??[]).map(p=>[p.target,p]))
  const plot=visible.filter(r=>r.values[x]!=null&&r.values[y]!=null)
  const max=Math.max(1,...plot.map(r=>r.values[x]!))*1.06
  const X=(r:Row)=>65+680*r.values[x]!/max
  const Y=(r:Row)=>300-260*r.values[y]!
  const color=(r:Row)=>colors[groups.indexOf(r.group)%colors.length]
  const delta=(r:Row,k:string)=>{
    const a=ref?.values[k],b=r.values[k]
    if(a==null||b==null)return '—'
    const d=b-a
    return (d>0?'+':'')+(k===y?number(100*d)+' 个百分点':score(k,d)+(a?' ('+number(100*d/a)+'%)':''))
  }
  const choices=rows.map(r=>({value:r.target,label:name(r)}))
  return <div className="ov-stack">
    <div className="pa-controls">
      <label>条件组<Select value={group} onChange={setGroup} options={[{value:'',label:'全部条件组'},...groups.map((g,i)=>({value:g,label:'组 '+(i+1)}))]}/></label>
      <label>成本轴<Select value={x} onChange={v=>{setX(v);setBudget(null)}} options={options(costFields)}/></label>
      <label>质量轴<Select value={y} onChange={setY} options={options(y==='accuracy'?['accuracy']:['em','f1','sp_f1','joint_f1'])}/></label>
      <label>每题预算<InputNumber min={0} style={{width:135}} placeholder="不限" value={budget} onChange={setBudget}/></label>
      <label>比较基准<Select value={ref?.target} onChange={setBase} options={choices.filter(c=>visible.some(r=>r.target===c.value))}/></label>
      <label>隐藏方法<Select mode="multiple" allowClear maxTagCount={1} value={hide} onChange={setHide} options={choices}/></label>
    </div>
    <small>左上方表示质量更高、成本更低。实心点为各组帕累托前沿。跨组差值仅供观察，缺失成本的记录不参与推荐。</small>
    {!data?<Pending error={error}/>:<>
      <svg className="ov-plot" viewBox="0 0 800 355" role="img" aria-label="质量与成本散点图">
        <text x="10" y="18">{fields[y]} ↑</text>
        {[0,1,2,3,4,5].map(i=><g key={i}>
          <path d={'M65 '+(300-52*i)+'h680'} stroke="#dfe4eb"/>
          <text x="10" y={305-52*i}>{i*20}%</text>
          <text textAnchor="middle" x={65+136*i} y="322">{score(x,max*i/5)}</text>
        </g>)}
        <text x="400" y="348" textAnchor="middle">{fields[x]} →</text>
        {groups.map(g=>{
          const line=plot.filter(r=>r.group===g&&points[r.target]?.frontier).sort((a,b)=>X(a)-X(b))
          return line.length>1&&<polyline key={g} stroke={color(line[0])} strokeDasharray="5 3" strokeWidth="2" fill="none"
            points={line.map(r=>X(r)+','+Y(r)).join(' ')}/>
        })}
        {plot.map((r,i)=><g key={r.target} tabIndex={0} role="button" aria-label={name(r)} onClick={()=>setBase(r.target)}
          onKeyDown={e=>{if(e.key==='Enter')setBase(r.target)}} style={{cursor:'pointer'}}>
          <title>{name(r)+' · '+score(x,r.values[x])+' · '+score(y,r.values[y])}</title>
          <circle cx={X(r)} cy={Y(r)} r={r===ref?9:6} fill={points[r.target]?.frontier?color(r):'white'} stroke={color(r)} strokeWidth="2"/>
          <text x={X(r)+9} y={Y(r)+(i%2?16:-10)}>{visible.indexOf(r)+1}</text>
        </g>)}
      </svg>
      <Table<Row> size="small" rowKey="target" pagination={false} dataSource={visible} scroll={{x:850}} columns={[
        {title:'方法 · 点击设为基准',render:(_,r,i)=><button className="pa-link" style={{color:color(r)}} onClick={()=>setBase(r.target)}>{i+1}. {name(r)} {r===ref?' · 基准':''}</button>},
        {title:fields[y],render:(_,r)=>score(y,r.values[y])},{title:'质量变化',render:(_,r)=>delta(r,y)},
        {title:fields[x],render:(_,r)=>score(x,r.values[x])},{title:'成本变化',render:(_,r)=>delta(r,x)},
        {title:'组内比较',render:(_,r)=>{
          const p=points[r.target]
          return <>{p?.recommended&&<Tag color="green">预算内最优</Tag>}{!p?.eligible?'未参与':p.frontier?
            <Tag color="blue">前沿</Tag>:'受支配于 '+p.dominated_by.map(t=>name(rows.find(r=>r.target===t)!)).join('、')}</>
        }},
      ]}/>
    </>}
  </div>
}

type Pair={left:RecordRow;right:RecordRow}
export function Pairs({rows,name}:Props){
  const [page,set]=useState(1)
  const [repeat,choose]=useState(0)
  const [outcome,pick]=useState('')
  const {data,error}=useAnalysis<{items:Pair[];total:number;counts:Record<string,number>}>('/overview/pairs',
    {targets:rows.map(r=>r.target),offset:(page-1)*10,repeat,outcome})
  const outcomes:Record<string,string>={both:'双方都对',left:'仅左侧对',right:'仅右侧对',neither:'双方都错',unknown:'未评分'}
  return <div className="ov-stack">
    {rows[0].group!==rows[1].group&&<Alert type="warning" title="两组实验条件不同，结果仅供观察。"/>}
    <Space wrap>重复轮次<Select value={repeat} onChange={v=>{choose(v);set(1)}} options={Array.from({length:Math.min(...rows.map(r=>Number(r.config.repeats)))},(_,i)=>({value:i,label:'第 '+(i+1)+' 次'}))}/>
      <Button onClick={()=>{pick('');set(1)}}>全部</Button>
      {data&&Object.entries(outcomes).map(([k,v])=><Button key={k} type={outcome===k?'primary':'default'} onClick={()=>{pick(k);set(1)}}>{v} {data.counts[k]??0}</Button>)}</Space>
    {!data?<Pending error={error}/>:<Table<Pair> rowKey={p=>p.left.qid} size="small" dataSource={data.items}
      pagination={{current:page,total:data.total,pageSize:10,showSizeChanger:false,onChange:set}}
      columns={[{title:'题目与标准答案',width:'46%',render:(_,p)=><><small>{p.left.qid}</small><p className="pa-question">{p.left.question}</p>
        <strong>{p.left.gold}</strong><div><TraceTools refs={[refFor(rows[0].source,p.left),refFor(rows[1].source,p.right)]}/></div></>},
        ...rows.map((r,i)=>({title:name(r),render:(_:unknown,p:Pair)=>{
          const a=i?p.right:p.left
          return <>{a.answer||'无答案'}<p>{a.status} · {score('em',a.scores.em??a.scores.accuracy)}</p></>
        }}))]}/>}
  </div>
}
