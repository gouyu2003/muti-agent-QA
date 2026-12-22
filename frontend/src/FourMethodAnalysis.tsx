import { useRef, useState } from 'react'
import { Alert, Button, Empty, Modal, Select, Table, Tag } from 'antd'
import { label, pct, Pending, useAnalysis, type Target } from './analysisCommon'
import RoundDetails, { type Question, type Side } from './RoundDetails'

type Page = { total: number; items: Question[] }
type Row = Question & { correct: number }
type Filters = { group: string; length: string; search: string }
type Bucket = { name: string; matches: (row: Row) => boolean }
type Drill = { group: string; bucket: Bucket }
const counts = ['全部答错', '1 种答对', '2 种答对', '3 种答对', '全部答对']
const agreement = [4, 3, 2, 1, 0].map(n => ({name: counts[n], matches: (q: Row) => q.correct === n}))
const partial = {name: '部分答对', matches: (q: Row) => q.correct > 0 && q.correct < 4}

// The questions API returns two methods per request. Join on question ID, never on page order.
function align(first: Page, second: Page, expected: number): Row[] | null {
  if ([first, second].some(p => p.total !== expected || p.items.length !== expected ||
    new Set(p.items.map(q => q.id)).size !== expected)) return null
  const other = new Map(second.items.map(q => [q.id, q]))
  const rows = []
  for (const q of first.items) {
    const r = other.get(q.id)
    if (!r || r.question !== q.question || r.group !== q.group || r.gold !== q.gold ||
        r.length !== q.length || q.sides.length !== 2 || r.sides.length !== 2) return null
    const sides = [...q.sides, ...r.sides]
    rows.push({...q, sides, correct: sides.filter(s => s.scores.em === 1).length})
  }
  return rows
}

function mean(values: (number | null)[], unit = 1) {
  const known = values.filter(v => v != null)
  return known.length ? (known.reduce((a,b) => a + b, 0) / known.length / unit).toFixed(2) : '—'
}

function Performance({rows, methods}: {rows: Row[]; methods: Target[]}) {
  const total = rows.length
  const oracle = rows.filter(q => q.correct > 0).length
  const metrics = methods.map((t,i) => {
    const sides = rows.map(q => q.sides[i])
    return {name: t.name, correct: sides.filter(s => s.scores.em === 1).length,
      calls: mean(sides.map(s => s.calls)), tokens: mean(sides.map(s => s.tokens)),
      reported: sides.filter(s => s.tokens != null).length, seconds: mean(sides.map(s => s.duration), 1000),
      superseded: sides.reduce((sum,s) => sum + (s.superseded ?? 0), 0)}
  })
  const best = Math.max(...metrics.map(m => m.correct))
  return <section className="evaluation-panel">
    <div className="pa-overview">
      <h3>四方法表现与成本 <small>共 {total} 题</small></h3>
      <div className="pa-oracle">Oracle 上限 <strong>{pct(oracle / total)}</strong>（{oracle}/{total}）
        <span>比最佳固定方法多答对 {oracle - best} 题 · 差 {Number(((oracle - best) * 100 / total).toFixed(2))} 个百分点</span>
      </div>
    </div>
    <Table size="small" rowKey="name" pagination={false} dataSource={metrics} scroll={{x: 740}}
      columns={[
        {title: '方法', dataIndex: 'name'},
        {title: '答对题数', render: (_, m) => m.correct + '/' + total},
        {title: '准确率', width: '24%', render: (_, m) => <div className="pa-accuracy">
          <span><i style={{width: pct(m.correct / total)}} /></span>
          <b className={m.correct === best ? 'pa-best' : ''}>{pct(m.correct / total)}</b>
        </div>},
        {title: '调用/题', dataIndex: 'calls'},
        {title: 'Token/题', render: (_, m) => <>{m.tokens}{m.reported < total && <small className="pa-meta">已上报 {m.reported}/{total}</small>}</>},
        {title: '秒/题', dataIndex: 'seconds'},
        {title: '被替代请求', dataIndex: 'superseded'},
      ]} />
    <small className="pa-four-note">Oracle 按每题至少一种方法答对计算，表示事后选择的理论上限。准确率采用末轮固定评分，成本只计有效调用。</small>
  </section>
}

function Breakdown({title, hint, groups, buckets, drill, onDrill}: {
  title: string; hint: string; groups: {group: string; rows: Row[]}[]; buckets: Bucket[]
  drill?: Drill; onDrill: (d: Drill) => void
}) {
  return <section className="evaluation-panel">
    <h3>{title}</h3>
    <p className="evaluation-hint">{hint}</p>
    <Table size="small" rowKey="group" pagination={false} scroll={{x: 510}} dataSource={groups}
      rowClassName={r => r.group ? '' : 'pa-total'}
      columns={[
        {title: '学科', render: (_,r) => label(r.group) || '合计'},
        {title: '题数', render: (_,r) => r.rows.length},
        ...buckets.map(bucket => ({title: bucket.name, key: bucket.name, align: 'center' as const,
          render: (_: unknown, {group,rows}: typeof groups[number]) => {
            const n = rows.filter(bucket.matches).length
            return n === 0 ? <span className="pa-zero">0</span> :
              <button type="button" className="pa-link" aria-label={(label(group) || '合计') + ' · ' + bucket.name + ' ' + n + ' 题'}
                aria-pressed={drill?.group === group && drill.bucket.name === bucket.name}
                onClick={() => onDrill({group,bucket})}>{n}</button>
          }})),
      ]} />
  </section>
}

function Details({row, methods}: {row: Row; methods: Target[]}) {
  const [chosen, setChosen] = useState<{target: Target; side: Side}>()
  return <div className="pa-detail">
    <pre>{row.question}</pre>
    <p><strong>标准答案 · {row.gold}</strong></p>
    <div className="pa-cost-scroll">
      <table aria-label={'题号 ' + row.id + ' 分方法开销'}>
        <thead><tr>{['方法','最终选择','结果','有效调用','Token','耗时（秒）','原始记录'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{methods.map((target,i) => {
          const side = row.sides[i]
          return <tr key={target.method}>
            <th scope="row">{target.name}</th>
            <td>{side.answer || '无有效答案'}</td>
            <td>{side.scores.em ? '答对' : '答错'}</td>
            <td>{side.calls ?? '—'}</td>
            <td>{side.tokens ?? '—'}</td>
            <td>{side.duration == null ? '—' : (side.duration / 1000).toFixed(3)}</td>
            <td><Button size="small" aria-label={target.name + ' 查看轨迹'}
              onClick={() => setChosen({target,side})}>查看轨迹</Button></td>
          </tr>
        })}</tbody>
      </table>
    </div>
    <Modal open={!!chosen} onCancel={() => setChosen(undefined)} footer={null} width={820}
      title={chosen && chosen.target.name + ' · 题号 ' + row.id}>
      {chosen && <RoundDetails {...chosen} question={row} />}
    </Modal>
  </div>
}

function Results({rows, methods}: {rows: Row[]; methods: Target[]}) {
  const [drill, setDrill] = useState<Drill>()
  const detail = useRef<HTMLElement>(null)
  const groups = [...new Set(rows.map(q => q.group))].sort().map(group => ({group,rows: rows.filter(q => q.group === group)}))
  if (groups.length > 1) groups.push({group:'',rows})
  const unique = methods.map((t,i) => ({name: t.name + ' 独赢', matches: (q: Row) => q.correct === 1 && q.sides[i].scores.em === 1}))
  const buckets = [...unique, partial, ...agreement]
  const visible = drill ? rows.filter(q => (!drill.group || drill.group === q.group) && drill.bucket.matches(q)) : rows
  function show(d: Drill) {
    setDrill(d)
    detail.current?.focus({preventScroll:true})
    detail.current?.scrollIntoView?.({block:'start'})
  }
  return <>
    <Performance rows={rows} methods={methods} />
    <div className="pa-breakdowns">
      <Breakdown title="四方法独赢情况" hint="仅该方法答对，其他三种都答错。点击题数查看对应题目。"
        groups={groups} buckets={unique} drill={drill} onDrill={show} />
      <Breakdown title="答题一致性与互补性" hint={'部分答对 ' + rows.filter(partial.matches).length + ' 题。点击题数查看四种方法的答案。'}
        groups={groups} buckets={agreement} drill={drill} onDrill={show} />
    </div>
    <section className="evaluation-panel pa-four-questions" ref={detail} tabIndex={-1} aria-label="四方法逐题对照">
      <div className="pa-overview">
        <h3>四方法逐题对照 <small aria-live="polite">共 {visible.length} 题</small></h3>
        <div className="pa-filter">
          {drill?.group && <Tag closable onClose={() => setDrill({...drill, group:''})}>{label(drill.group)}</Tag>}
          <Select aria-label="四方法答题结果" value={drill?.bucket.name ?? ''}
            options={[{label:'全部结果',value:''}, ...buckets.map(b => ({label:b.name,value:b.name}))]}
            onChange={value => {
              const bucket = buckets.find(b => b.name === value)
              setDrill(bucket ? {group: drill?.group ?? '', bucket} : undefined)
            }} />
          {drill && <Button onClick={() => setDrill(undefined)}>清除筛选</Button>}
        </div>
      </div>
      <small className="pa-four-guide">点击行首的展开按钮，查看完整题目、四种方法的开销和原始轨迹。</small>
      <Table<Row> key={JSON.stringify([drill?.group,drill?.bucket.name])} rowKey="id" size="small" scroll={{x: 850}}
        dataSource={visible} pagination={{pageSize:10,showSizeChanger:false}}
        expandable={{expandedRowRender:q => <Details row={q} methods={methods} />}}
        columns={[
          {title:'题目与标准答案', width:'35%', render:(_,q) => <>
            <small>{label(q.group)} · {q.id}　标准答案 {q.gold}</small>
            <div className="pa-stem">{q.question.split('\n\nOptions\n')[0]}</div>
          </>},
          ...methods.map((t,i) => ({title:t.name,key:t.method,render:(_:unknown,q:Row) => {
            const s = q.sides[i]
            return <Tag color={s.scores.em ? 'success' : 'error'}>{s.answer || '—'} · {s.scores.em ? '答对' : '答错'}</Tag>
          }})),
          {title:'结果', render:(_,q) => q.correct === 1 ? unique[q.sides.findIndex(s => s.scores.em)].name : counts[q.correct]},
        ]} />
    </section>
  </>
}

export default function FourMethodAnalysis({methods, group, length, search}: Filters & {methods: Target[]}) {
  // All current MMLU-Pro manifests fit in one page. Keep filtering local to the verified snapshot.
  const query = (start: number) => ({targets:methods.slice(start,start + 2).map(t => t.value), limit:100})
  const first = useAnalysis<Page>('/analysis/questions', query(0))
  const second = useAnalysis<Page>('/analysis/questions', query(2))
  if (!first.data || !second.data) return <Pending error={first.error || second.error} />
  const rows = align(first.data, second.data, methods[0].source.count)
  if (!rows) return <Alert type="error" showIcon title="四种方法的题单不完整或未对齐，无法计算综合对比。" />
  const filtered = rows.filter(q => (!group || group === q.group) && (!length || q.length === length) && q.id.includes(search))
  if (!filtered.length) return <Empty description="没有符合筛选条件的题目" />
  return <Results key={JSON.stringify([group,length,search])} methods={methods} rows={filtered} />
}
