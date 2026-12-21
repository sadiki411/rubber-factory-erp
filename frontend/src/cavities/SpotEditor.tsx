import { useState, type MouseEvent } from 'react'
import { App, Button, Input, Modal } from 'antd'
import { DeleteOutlined, ZoomInOutlined } from '@ant-design/icons'
import { spotLabel, viewTransform, zoneAt, type Layout, type Perspective, type Projection, type Spot } from './layout'

const radius = 106
const center = 170
const numberOf = (index: number) => String.fromCodePoint(0x2460 + index)

interface RingProps {
  spots: Spot[]
  view: Projection
  change?: (spots: Spot[]) => void
  mini?: boolean
}

function Ring({ spots, view, change, mini }: RingProps) {
  const { message } = App.useApp()
  function place(event: MouseEvent<SVGSVGElement>) {
    const ctm = event.currentTarget.getScreenCTM()
    if (!change || !ctm) return
    const target = (event.target as Element).closest('[data-marker]')
    if (target) {
      change(spots.filter(s => s.id !== target.getAttribute('data-marker')))
      return
    }
    const hit = new DOMPoint(event.clientX, event.clientY).matrixTransform(ctm.inverse())
    const x = view.x((hit.x - center) / radius)
    const y = view.y((hit.y - center) / radius)
    if (Math.abs(x) > 1.2 || Math.abs(y) > 1.2) return
    if (spots.length >= 20) return void message.info('每孔最多标注 20 个位置')
    let id = 1
    while (spots.some(s => s.id === String(id))) id++
    change([...spots, { id: String(id), x, y, zone: zoneAt(x, y), note: '' }])
  }
  return <svg viewBox={mini ? '32 32 276 276' : '0 0 340 340'} aria-label={mini ? '孔内位置预览' : 'O 型圈定位图'}
    className="cad-ring" onClick={change ? place : undefined} textAnchor="middle" fill="#164677">
    <g transform={`translate(${center} ${center})`}>
      <circle r={radius} fill="#deedfb" stroke="#215481" strokeWidth={mini ? 6 : 2}/>
      <circle r={radius * .78} fill="none" stroke="#4987be" strokeWidth="1.6" strokeDasharray="6 4"/>
      <circle r={radius * .56} fill="white" stroke="#215481" strokeWidth={mini ? 6 : 2}/>
      <path d="M-128 0H128M0 -128V128" stroke="#83a3be" strokeDasharray="11 3 2 3"/>
      {!mini && <>
        {Array.from({ length: 12 }, (_, i) => <path key={i} transform={`rotate(${i * 30})`}
          d={i % 3 ? 'M0 -111v-9' : 'M0 -111v-15'} stroke="#215481" strokeWidth="2"/>)}
        <g fontSize="14" fontWeight="700">
          <text y="-132">12点</text><text x="145" y="5">3点</text>
          <text y="143">6点</text><text x="-145" y="5">9点</text>
        </g>
        <g fontSize="12">
          <text y="-154">{view.top}</text><text y="164">{view.bottom}</text>
          <text transform="translate(-150 -76)" style={{ writingMode: 'vertical-rl' }}>{view.left}</text>
          <text transform="translate(150 -76)" style={{ writingMode: 'vertical-rl' }}>{view.right}</text>
        </g>
      </>}
      {spots.map((s, i) => <g key={s.id} data-marker={s.id}
        transform={`translate(${view.x(s.x) * radius} ${view.y(s.y) * radius})`}>
        <circle r={mini ? 15 : 11} fill="#ce1533" stroke="#fff" strokeWidth={mini ? 4 : 2}/>
        {!mini && <>
          <path d="M-17 0h7M10 0h7M0 -17v7M0 10v7" stroke="#b60825" strokeWidth="2"/>
          <text y="4" fill="white" fontWeight="700" fontSize="12">{i + 1}</text>
          <title>{numberOf(i)} {spotLabel(s, view)} {s.note}</title>
        </>}
      </g>)}
    </g>
  </svg>
}

interface Props {
  layout: Layout
  perspective: Perspective
  code: string
  spots: Spot[]
  busy: boolean
  direct: boolean
  save?: (spots: Spot[]) => void
}

function SpotDialog({ layout, perspective, code, spots, busy, direct, save, close }: Props & { close: () => void }) {
  const [mode, setMode] = useState(perspective)
  const [draft, setDraft] = useState(spots)
  const view = viewTransform(layout, mode)
  return <Modal open centered width={420} className="cad-modal cad-spot-dialog" maskClosable={false}
    title={code + ' · 孔内精准位置'} onCancel={close} closable={!busy} keyboard={!busy}
    footer={<>
      <Button disabled={busy} onClick={close}>{save ? '取消' : '关闭'}</Button>
      {save && <Button type="primary" loading={busy} onClick={() => save(draft)}>{direct ? '保存孔内位置' : '确认带回草稿'}</Button>}
    </>}>
    <div className="cad-views">
      {(['lower', 'upper'] as const).map(v => <Button key={v} aria-pressed={mode === v}
        type={mode === v ? 'primary' : 'default'} onClick={() => setMode(v)}>{v === 'lower' ? '下模视角' : '上模掀开视角'}</Button>)}
    </div>
    {mode !== 'lower' && <div className="cad-mirror">{view.title}</div>}
    <Ring spots={draft} view={view} change={save && !busy ? setDraft : undefined}/>
    <div className="cad-spot-hint">{draft.length}/20 · {save ? '点图添加，点红点或列表位置删除' : '只读查看'}</div>
    {draft.map((s, i) => <div className="cad-spot-row" key={s.id}>
      {save ? <>
        <Button danger type="text" disabled={busy} icon={<DeleteOutlined/>} aria-label={`删除位置 ${i + 1}`}
          onClick={() => setDraft(draft.filter(p => p !== s))}>{numberOf(i)} {spotLabel(s, view)}</Button>
        <Input maxLength={60} disabled={busy} placeholder="备注（选填）" aria-label={`位置 ${i + 1} 备注`} value={s.note}
          onChange={e => setDraft(draft.map(p => p === s ? { ...p, note: e.target.value } : p))}/>
      </> : <span>{numberOf(i)} {spotLabel(s, view)} {s.note}</span>}
    </div>)}
  </Modal>
}

export function SpotEditor(props: Props) {
  const [open, setOpen] = useState(false)
  const { layout, perspective, spots, save, busy, direct } = props
  const view = viewTransform(layout, perspective)
  return <section className="cad-spots">
    <strong>孔内精准位置（O型圈定点）</strong>
    <div className="cad-spot-row">
      <button className="cad-mini" type="button" aria-label="放大孔内预览" disabled={busy} onClick={() => setOpen(true)}>
        <Ring mini spots={spots} view={view}/>
      </button>
      <Button icon={<ZoomInOutlined/>} disabled={busy} onClick={() => setOpen(true)}>
        {save ? '放大标注孔内位置' : '放大查看孔内位置'}
      </Button>
    </div>
    {spots.map((s, i) => <div key={s.id}>{numberOf(i)} {spotLabel(s, view)} {s.note}</div>)}
    {open && <SpotDialog {...props} close={() => setOpen(false)} save={save && (next => {
      save(next)
      if (!direct) setOpen(false)
    })}/>}
  </section>
}
