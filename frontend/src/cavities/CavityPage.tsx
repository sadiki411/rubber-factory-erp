import { useState } from 'react'
import { Alert, App, Button, Empty, Input, Modal, Skeleton, Switch } from 'antd'
import { ArrowLeftOutlined, EditOutlined, HistoryOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { useReadOnly } from '../access'
import { CavityDrawing } from './CavityDrawing'
import { LayoutEditor } from './LayoutEditor'
import { SpotEditor } from './SpotEditor'
import { activePoints, cavityApi, defects, faces, geometry, kinds, matchesFace, spotSummary, viewTransform, type Cell, type Diagram, type Perspective, type Spot } from './layout'

const actions: Record<string, string> = {
  LAYOUT: '保存布局', OPEN_REPAIR: '登记待修', DEAD_CAVITY: '标为死定点', FINISH: '已修好 / 完成', DELETE: '删除误报',
  UNDO: '撤回上次操作', RELEASE: '解除死定点', REOPEN: '撤回完工，重开待修', EDIT: '保存更正', MOUNT: '紧急带病上模',
}

function History({ data, perspective, code = '' }: { data: Diagram; perspective: Perspective; code?: string }) {
  const result = useQuery({
    queryKey: ['cavity-history', data.mold_id, code, data.revision],
    queryFn: () => cavityApi.history(data.mold_id, code),
  })
  if (result.isError) return <Alert type="error" title="履历读取失败" action={<Button onClick={() => void result.refetch()}>重试</Button>}/>
  if (!result.data) return <Skeleton active/>
  if (!result.data.events.length) return <Empty description="暂无履历" image={Empty.PRESENTED_IMAGE_SIMPLE}/>
  const view = viewTransform(data.layout!, perspective)
  return <div className="cad-history"><small>{view.title} · 坐标按发生时记录</small>{result.data.events.map(event => {
    const { after, before } = event
    return <article key={event.id}>
      <strong>{event.code} {actions[event.action]}</strong>
      <div>{dayjs(event.created_at).format('YYYY-MM-DD HH:mm:ss')} · {event.actor}</div>
      {event.action === 'LAYOUT' && after.layout && <div>{kinds[after.layout.kind]} · {geometry(after.layout).total} 孔 · 默认 {after.default ?? '未填'}</div>}
      {after.remapped_rows && <div>已按物理位置反向重排行号 · 共 {Object.keys(after.remapped_rows).length} 排</div>}
      {event.action === 'EDIT' && <div>改前 {[before.face, before.defect, before.note, before.method, spotSummary(before.spots, view)].filter(Boolean).join(' · ')}</div>}
      <div>{[after.face, after.defect, after.note, after.method, spotSummary(after.spots, view)].filter(Boolean).join(' · ')}</div>
      {after.points && <div>{after.run_id ? '任务 #' + after.run_id : '单独上模'} · {after.points.map(p => [p.code, p.face, p.defect, p.note, spotSummary(p.spots, view)].filter(Boolean).join(' ')).join('、')}</div>}
    </article>
  })}</div>
}

interface EditProps {
  data: Diagram
  busy: boolean
  save: (command: object) => void
}

function PointPanel({ data, busy, save, selected, clear, perspective }: EditProps & { selected: Cell[]; clear: () => void; perspective: Perspective }) {
  const { modal } = App.useApp()
  const writable = !useReadOnly() && data.writable
  const cell = selected[0]
  const p = selected.length === 1 ? data.points.find(item => item.code === cell.code) : undefined
  const dead = p?.status === 'DEAD_CAVITY', open = p?.status === 'OPEN_REPAIR', fixed = p?.status === 'FIXED'
  const [editing, setEditing] = useState(false)
  const [face, setFace] = useState(open || dead ? p.face : '下模')
  const [defect, setDefect] = useState(open || dead ? p.defect : '')
  const [draft, setDraft] = useState<Spot[]>()
  const [note, setNote] = useState('')
  const [method, setMethod] = useState('')
  const codes = selected.map(c => c.code)
  const act = (action: string, confirm = false) => {
    const send = () => save({ action, codes, face, ...(defect ? { defect } : {}), note, method, ...(draft ? { spots: draft } : {}) })
    if (!confirm) return send()
    modal.confirm({
      title: actions[action] + '？',
      content: <div className="cad-confirm">{data.asset_code} · {codes.join('、')}
        {action === 'DEAD_CAVITY' && <p>将长期标为 ×，只有管理员可解除。参考有效孔数会减少。</p>}
      </div>,
      okButtonProps: { danger: true }, okText: actions[action], cancelText: '返回核对', onOk: send,
      className: 'cad-modal', maskClosable: false,
    })
  }
  const choices = (items: string[], value: string, change: (v: string) => void) =>
    <div className="cad-choices">{items.map(item => <button type="button" key={item} aria-pressed={value === item}
      onClick={() => change(item)}>{item}</button>)}</div>
  const showFields = editing || (!open && !dead)
  return <>
    <div className="cad-tools"><strong>{codes.length > 1 ? `已选 ${codes.length} 孔` : `${cell.number}号 · ${cell.label}`}</strong>
      <Button onClick={clear}>取消选择</Button></div>
    <div className="cad-codes">{codes.join('、')}</div>
    {p && <p><b>{dead ? '死定点' : open ? '待修' : fixed ? '已修好' : '正常'} · 累计修模 {p.repairs} 次</b><br/>
      {[p.face, p.defect, p.note, p.method].filter(Boolean).join(' · ')}</p>}
    {selected.length === 1 && data.layout && <SpotEditor layout={data.layout} perspective={perspective} code={cell.code}
      spots={draft ?? p?.spots ?? []} busy={busy} direct={open || dead}
      save={!writable ? undefined : open || dead ? spots => save({ action: 'EDIT', codes, spots }) : setDraft}/>}
    {fixed && writable && !!p.spots?.length && !editing && draft === undefined && <small>显示上次完工位置。再次登记时，请放大确认本次位置。</small>}
    {writable && <fieldset disabled={busy} className="cad-actions">
      {showFields && <>
        <b>所属模面</b>{choices(faces, face, setFace)}
        <b>缺陷类型</b>{choices(defects, defect, setDefect)}
      </>}
      {(showFields || open || (dead && data.admin)) && <Input aria-label="定点备注" value={note} maxLength={300} onChange={e => setNote(e.target.value)}
        placeholder={open && !editing ? '转死定点原因（可选）' : dead && !editing ? '解除原因（可选）' : '备注或死穴原因（可选）'}/>}
      {((open && !editing) || (editing && fixed)) && <Input aria-label="修模方式" maxLength={300} value={method} onChange={e => setMethod(e.target.value)} placeholder="修模方式（选填，如打磨、补焊）"/>}
      {editing ? <>
        <Button type="primary" onClick={() => act('EDIT')}>保存更正</Button>
        <Button onClick={() => { setEditing(false); setNote(''); setMethod(''); setFace(fixed ? '下模' : face); setDefect(fixed ? '' : defect); setDraft(undefined) }}>取消编辑</Button>
      </> : <>
        {open && <Button type="primary" onClick={() => act('FINISH')}>已修好 / 完成</Button>}
        {!open && !dead && <Button danger type="primary" disabled={!defect} onClick={() => act('OPEN_REPAIR')}>标为待修定点{codes.length > 1 ? ` · ${codes.length} 孔` : ''}</Button>}
        {!dead && <Button className="cad-dark" onClick={() => act('DEAD_CAVITY', true)}>{open ? '转为死定点' : '标为死定点'}</Button>}
        {fixed && <Button onClick={() => act('REOPEN', true)}>撤回完工，重开待修</Button>}
        {dead && (data.admin ? <Button danger onClick={() => act('RELEASE', true)}>解除死定点</Button> : <small>仅管理员可解除死定点</small>)}
        {p && <div className="cad-tools">
          {(open || dead || fixed) && <Button onClick={() => { setEditing(true); setNote(p.note); setMethod(p.method); setFace(p.face); setDefect(p.defect) }}>编辑记录</Button>}
          {(open || fixed) && <Button danger onClick={() => act('DELETE', true)}>删除误报</Button>}
          {(!dead || data.admin) && <Button onClick={() => act('UNDO', true)}>撤回上次操作</Button>}
        </div>}
      </>}
    </fieldset>}
    {selected.length === 1 && <><h4>此孔完整履历</h4><History data={data} code={cell.code} perspective={perspective}/></>}
  </>
}

function Workspace({ data, busy, save, refresh }: EditProps & { refresh: () => void }) {
  const { message } = App.useApp()
  const readOnly = useReadOnly() || !data.writable
  const [editing, setEditing] = useState(false)
  const [history, setHistory] = useState(false)
  const [heat, setHeat] = useState(false)
  const [perspective, setPerspective] = useState<Perspective>('lower')
  const [face, setFace] = useState('')
  const [selected, setSelected] = useState<Cell[]>([])
  const [multi, setMulti] = useState(false)
  const [revision, setRevision] = useState(data.revision)
  if (revision !== data.revision) {
    // Clear the form but keep the operator's mirror, heat and zoom during repairs.
    setRevision(data.revision)
    setSelected([])
    setEditing(false)
    setMulti(false)
  }
  const { open, dead, effective } = activePoints(data)
  const layout = data.layout
  const pick = (cell: Cell) => {
    if (busy) return
    if (!multi) return setSelected([cell])
    if (data.points.some(p => cell.code === p.code && ['OPEN_REPAIR', 'DEAD_CAVITY'].includes(p.status))) {
      void message.info('已有定点，请退出多选后单独处理')
      return
    }
    setSelected(prev => prev.some(s => s.code === cell.code) ? prev.filter(s => s.code !== cell.code) : [...prev, cell])
  }
  const pointByCode = (code: string) => layout && pick(geometry(layout).cells.find(c => c.code === code)!)
  const matching = open.filter(p => matchesFace(p, face))
  return <>
    <header className="cad-head">
      <div><h2>{data.asset_code} · 穴位图</h2>
        {layout && <div className="cad-summary">
          <span>{kinds[layout.kind]}</span><span>总孔 {effective + dead}</span><span>参考有效 <b>{effective}</b></span>
          <span className="cad-red">待修 {open.length} 孔</span><span>死穴 {dead}</span>
        </div>}
      </div>
      {!editing && <div className="cad-tools">
        <Button onClick={refresh}>刷新</Button>
        {layout && <Button icon={<HistoryOutlined/>} onClick={() => setHistory(true)}>修模履历</Button>}
        {!readOnly && <Button icon={<EditOutlined/>} type={layout ? 'default' : 'primary'} onClick={() => setEditing(true)}>{layout ? '编辑穴位布局' : '建立穴位图'}</Button>}
      </div>}
    </header>
    {editing && !readOnly ? <LayoutEditor data={data} busy={busy} save={save} cancel={() => setEditing(false)}/> : !layout ?
      <Empty className="cad-panel" description="这副模具尚未建图"/> :
      <div className="cad-workspace">
        <section className="cad-panel">
          <div className="cad-tools">
            {['', '上模', '下模'].map(f => <Button key={f} aria-pressed={face === f} type={face === f ? 'primary' : 'default'}
              onClick={() => { setFace(f); setSelected([]) }}>{f ? '只看' + f + '待修' : '全部'}</Button>)}
          </div>
          <div className="cad-tools cad-switches">
            <label><Switch checked={heat} onChange={setHeat}/> 显示历史修模热力</label>
            {!readOnly && <label><Switch checked={multi} onChange={v => { setMulti(v); setSelected([]) }}/> 连点多选</label>}
          </div>
          <CavityDrawing asset={data.asset_code} layout={layout} points={data.points} selected={selected.map(c => c.code)}
            perspective={perspective} onPerspective={setPerspective} face={face} heat={heat} onPick={pick}/>
          <div className="cad-totals">生成总孔数 <b>{effective + dead}</b> 台账默认 <b>{data.default_cavities ?? '未填'}</b>
            {data.default_cavities !== effective + dead && !readOnly && <Button type="link" onClick={() => setEditing(true)}>核对并同步</Button>}
          </div>
        </section>
        <aside className="cad-panel" aria-live="polite">
          {selected.length ? <PointPanel key={selected.map(s => s.code).join(',')} data={data} save={save} busy={busy} selected={selected} clear={() => setSelected([])} perspective={perspective}/> :
            <><h3>{face || '全部模面'} · 待修 {matching.length} 孔</h3>
              <p>{multi ? '连续选择正常孔，再统一登记缺陷。' : readOnly ? '只读查看，点孔查看履历。' : '点孔查看和处理，或开启连点多选。'}</p>
              {!multi && matching.map(p => <button key={p.code} className="cad-issue" onClick={() => pointByCode(p.code)}>
                <strong>{p.number}号 · {p.code}</strong><span>{p.face} · {p.defect}</span>{p.note && <small>{p.note}</small>}
                {!!p.spots?.length && <small>{spotSummary(p.spots, viewTransform(layout, perspective))}</small>}
              </button>)}
            </>}
        </aside>
      </div>}
    <Modal open={history} title={data.asset_code + ' · 修模履历'} footer={null} className="cad-modal" onCancel={() => setHistory(false)} destroyOnHidden>
      {history && layout && <History data={data} perspective={perspective}/>}
    </Modal>
  </>
}

export default function CavityPage() {
  const id = Number(useParams().id)
  const navigate = useNavigate()
  const client = useQueryClient()
  const { message } = App.useApp()
  const key = ['cavities', id]
  const query = useQuery({ queryKey: key, queryFn: () => cavityApi.read(id), retry: false, refetchOnWindowFocus: false })
  const change = useMutation({
    mutationFn: (command: object) => cavityApi.save(id, { ...command, revision: query.data!.revision }),
    onSuccess: result => {
      client.setQueryData(['cavities', result.mold_id], result)
      for (const prefix of ['mold', 'molds', 'operations', 'production', 'mount-check', 'cavity-history']) {
        void client.invalidateQueries({ queryKey: [prefix] })
      }
      void message.success({ key: 'cavity-saved', content: '已保存 · ' + result.asset_code, duration: 1.4 })
    },
    onError: (e: Error) => void message.error(e.message),
  })
  return <div className="page-container cad-page">
    <Button type="text" icon={<ArrowLeftOutlined/>} onClick={() => navigate(-1)}>返回</Button>
    {query.isError ? <Alert type="error" title="穴位图读取失败" description={query.error.message} action={<Button onClick={() => void query.refetch()}>重试</Button>}/> :
      query.data ? <Workspace key={id} data={query.data} save={change.mutate} busy={change.isPending} refresh={() => void query.refetch()}/> : <Skeleton active/>}
  </div>
}
