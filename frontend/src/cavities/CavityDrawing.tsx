import { useId, useMemo, useRef, useState, type PointerEvent } from 'react'
import { App, Button, Input } from 'antd'
import { MinusOutlined, PlusOutlined, PrinterOutlined, UndoOutlined } from '@ant-design/icons'
import { findCell, geometry, matchesFace, spotSummary, viewTransform, type Cell, type Layout, type Perspective, type Point } from './layout'
import './cavities.css'

interface Props {
  layout: Layout
  asset: string
  points: Point[]
  selected?: string[]
  onPick?: (cell: Cell) => void
  editing?: boolean
  heat?: boolean
  face?: string
  compact?: boolean
  perspective?: Perspective
  onPerspective?: (value: Perspective) => void
}

type Position = { x: number; y: number }
const initial = { x: 0, y: 0, scale: 1 }
const distance = (a: Position, b: Position) => Math.hypot(a.x - b.x, a.y - b.y)
const mid = (a: Position, b: Position) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })

function printDrawing(svg: SVGSVGElement, title: string, face: string) {
  const frame = document.createElement('iframe')
  frame.style.cssText = 'position:fixed;width:1px;height:1px;right:0;bottom:0;border:0'
  document.body.append(frame)
  const win = frame.contentWindow!
  const doc = win.document
  const style = doc.createElement('style')
  const landscape = svg.viewBox.baseVal.width > svg.viewBox.baseVal.height
  style.textContent = `@page { size: A4 ${landscape ? 'landscape' : 'portrait'}; margin: 10mm; }
    body {margin:0; text-align:center; font: 12pt sans-serif; print-color-adjust:exact; -webkit-print-color-adjust:exact}
    svg { display:block; width:100%; height:${landscape ? 174 : 260}mm }`
  doc.head.append(style)
  const copy = svg.cloneNode(true) as SVGSVGElement
  copy.removeAttribute('style')
  copy.querySelectorAll('[data-selection]').forEach(node => node.remove())
  doc.body.append(copy, `${title} · ${face ? '只看' + face + '待修' : '全部模面'} · 红色待修 × 死定点 · 红白小点为孔内位置`)
  win.onafterprint = () => frame.remove()
  win.focus()
  win.print()
  window.setTimeout(() => frame.remove(), 120000)
}

export function CavityDrawing({ layout, asset, points, selected = [], onPick, editing, heat, face = '', compact, perspective, onPerspective }: Props) {
  const grid = useId().replace(/[^a-zA-Z0-9]/g, '')
  const { cells, width, height, rows, x0, radius: r } = useMemo(() => geometry(layout), [layout])
  const states = useMemo(() => new Map(points.map(point => [point.code, point])), [points])
  const { message } = App.useApp()
  const [localView, setLocalView] = useState<Perspective>('lower')
  const current = perspective ?? localView
  const projection = viewTransform(layout, current)
  const [located, setLocated] = useState('')
  const viewport = useRef<HTMLDivElement>(null)
  const svg = useRef<SVGSVGElement>(null)
  const pointers = useRef(new Map<number, Position>())
  const transform = useRef(initial)
  const tap = useRef<{ start: Position; code: string } | null>(null)
  const x = (value: number) => projection.x(value, width)
  const y = (value: number) => projection.y(value, height)
  const view = (next: typeof initial) => {
    const box = viewport.current!
    const limit = (size: number, value: number) => Math.sign(value) * Math.min(Math.abs(value), size * (next.scale - 1) / 2)
    const t = { ...next, x: limit(box.clientWidth, next.x), y: limit(box.clientHeight, next.y) }
    transform.current = t
    svg.current!.style.transform = `translate(${t.x}px,${t.y}px) scale(${t.scale})`
  }
  const zoom = (factor: number, anchor = { x: 0, y: 0 }, pan = { x: 0, y: 0 }) => {
    const t = transform.current
    const scale = Math.min(40, Math.max(1, t.scale * factor))
    view({ scale, x: anchor.x + (t.x - anchor.x) * scale / t.scale + pan.x,
      y: anchor.y + (t.y - anchor.y) * scale / t.scale + pan.y })
  }
  const down = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    const start = { x: e.clientX, y: e.clientY }
    pointers.current.set(e.pointerId, start)
    const code = (e.target as Element).closest('[data-code]')?.getAttribute('data-code') || ''
    tap.current = pointers.current.size === 1 ? { start, code } : null
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  const move = (e: PointerEvent<HTMLDivElement>) => {
    const prev = pointers.current.get(e.pointerId)
    if (!prev) return
    const pos = { x: e.clientX, y: e.clientY }
    pointers.current.set(e.pointerId, pos)
    if (tap.current && distance(tap.current.start, pos) > 6) tap.current = null
    const other = [...pointers.current].find(([id]) => id !== e.pointerId)?.[1]
    if (!other) {
      if (!tap.current) zoom(1, undefined, { x: pos.x - prev.x, y: pos.y - prev.y })
      return
    }
    const before = mid(prev, other), after = mid(pos, other)
    const rect = e.currentTarget.getBoundingClientRect()
    zoom(distance(pos, other) / Math.max(1, distance(prev, other)),
      { x: before.x - rect.left - rect.width / 2, y: before.y - rect.top - rect.height / 2 },
      { x: after.x - before.x, y: after.y - before.y })
  }
  const pick = (cell: Cell) => {
    setLocated(onPick ? '' : cell.code)
    onPick?.(cell)
  }
  const end = (e: PointerEvent<HTMLDivElement>) => {
    const hit = tap.current
    pointers.current.delete(e.pointerId)
    tap.current = null
    if (!hit || e.type !== 'pointerup' || distance(hit.start, { x: e.clientX, y: e.clientY }) > 6) return
    const cell = cells.find(c => c.code === hit.code)
    if (cell) pick(cell)
  }
  const locate = (q: string) => {
    const cell = findCell(cells, q)
    if (!cell) return void message.info('未找到有效孔位，请输入顺号或 R1-C1 等坐标')
    const box = viewport.current!
    const unit = Math.min(box.clientWidth / width, box.clientHeight / height)
    const scale = Math.min(40, Math.max(2, 1.3 / unit))
    view({ scale, x: (width / 2 - x(cell.x)) * scale * unit, y: (height / 2 - y(cell.y)) * scale * unit })
    setLocated(cell.code)
  }
  const changeView = (next: Perspective) => {
    view(initial)
    if (onPerspective) onPerspective(next)
    else setLocalView(next)
  }
  const stampLeft = layout.stamp.startsWith('左')
  const stampY = y(layout.stamp.endsWith('前') ? height - 88 : 88)
  const hinge = layout.hinge
  const horizontal = hinge === '前' || hinge === '后'
  const largeRing = layout.shape === 'ring' && r >= 28
  const hit = r + 4
  return <div className="cad-drawing">
    <div className="cad-views">
      {(['lower', 'upper', 'mirror'] as const).map((v, i) => <Button key={v} aria-pressed={current === v}
        type={current === v ? 'primary' : v === 'mirror' ? 'text' : 'default'}
        onClick={() => changeView(v === 'mirror' && current === v ? 'lower' : v)}>
        {['下模视图', '上模掀开视图', '⇄ 左右镜像'][i]}
      </Button>)}
    </div>
    <div className="cad-tools">
      <Button aria-label="缩小" icon={<MinusOutlined />} onClick={() => zoom(1 / 1.45)} />
      <Button aria-label="放大" icon={<PlusOutlined />} onClick={() => zoom(1.45)} />
      <Button icon={<UndoOutlined />} onClick={() => { changeView('lower'); setLocated('') }}>重置</Button>
      {!compact && !editing && <Button icon={<PrinterOutlined />} onClick={() => printDrawing(svg.current!, projection.title, face)}>打印 A4 穴位图</Button>}
      {!editing && <Input.Search aria-label="按孔号搜索" className="cad-search" placeholder="顺号或 R1-C1" enterButton="定位" onSearch={locate} />}
    </div>
    {current !== 'lower' && <div className="cad-mirror">{projection.title}</div>}
    <div ref={viewport} className="cad-viewport" style={{ aspectRatio: `${width}/${height}` }}
      onPointerDown={down} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
      onLostPointerCapture={e => { pointers.current.delete(e.pointerId); tap.current = null }}>
      <svg ref={svg} viewBox={`0 0 ${width} ${height}`} xmlns="http://www.w3.org/2000/svg" aria-label={asset + ' 穴位图'}
        textAnchor="middle" fontFamily="Arial, Microsoft YaHei, sans-serif" fill="#164677">
        <defs><pattern id={grid} width="14" height="14" patternUnits="userSpaceOnUse">
          <path d="M0 14V0H14" stroke="#d8e7f4" strokeWidth=".9" fill="none" />
        </pattern></defs>
        <rect width={width} height={height} fill="white" />
        <rect width={width} height={height} fill={`url(#${grid})`} />
        <text x={width / 2} y={28} fontSize="20" fontWeight="700" textLength={asset.length > 16 ? width - 32 : undefined} lengthAdjust="spacingAndGlyphs">{asset} · {current === 'upper' ? '上模掀开' : current === 'mirror' ? '左右镜像' : '下模'}</text>
        <text x={width / 2} y={58} fontSize="18" fontWeight="600">{projection.top}</text>
        <text x={width / 2} y={height - 44} fontSize="18" fontWeight="600">{projection.bottom}</text>
        <text x={width / 2} y={height - 16} fontSize="16">长 × 宽 {layout.width ?? '—'} × {layout.height ?? '—'} mm</text>
        <rect x="40" y="70" width={width - 80} height={height - 140} rx="8" stroke="#205283" strokeWidth="3" fill="none"/>
        <rect x="46" y="76" width={width - 92} height={height - 152} rx="4" stroke="#729bba" fill="none"/>
        <text x={x(20)} y={height / 2 + 6} fontSize="20">左</text>
        <text x={x(width - 20)} y={height / 2 + 6} fontSize="20">右</text>
        {layout.stamp && <g><path transform={`translate(${x(stampLeft ? 61 : width - 61)} ${stampY})`} d="M0 -9L9 0L0 9L-9 0Z" fill="#c17b13"/>
          <text x={x(stampLeft ? 98 : width - 98)} y={stampY + 5} fontSize="13">钢印角</text></g>}
        {hinge && <g transform={`translate(${x(horizontal ? width / 2 : hinge === '左' ? 58 : width - 58)} ${y(horizontal ? hinge === '前' ? height - 90 : 90 : height / 2)}) rotate(${horizontal ? 0 : -90})`}>
          <text y="5" fontSize="14">活页孔侧</text>
          {[-40, 40].map(cx => <circle key={cx} cx={cx} r="6" fill="white" stroke="#164677" strokeWidth="2"/>)}
        </g>}
        {rows.map(row => <text key={row.row} x={x(x0 - r - 12)} y={y(row.y)} dominantBaseline="central" fontSize="13" textAnchor={projection.flipX ? 'start' : 'end'}>{row.label}</text>)}
        {cells.map(cell => {
          if (!cell.number && !editing) return null
          const p = states.get(cell.code)
          const dead = p?.status === 'DEAD_CAVITY'
          const red = p && matchesFace(p, face)
          const stroke = dead ? '#152435' : red ? '#ba1d2b' : '#2670ab'
          const color = dead ? '#263746' : red ? '#da2a39' : '#f5fbff'
          const label = cell.label + ' ' + cell.code + (cell.number ? ` · ${cell.number}号` : ' · 无孔')
          const marked = selected.includes(cell.code) || located === cell.code
          return <g key={cell.code} transform={`translate(${x(cell.x)} ${y(cell.y)})`} data-code={cell.code}
            role="button" aria-label={label} aria-pressed={marked} tabIndex={0} style={{ cursor: 'pointer' }}
            onClick={event => { if (event.detail === 0) pick(cell) }}
            onKeyDown={event => { if (['Enter', ' '].includes(event.key)) { event.preventDefault(); pick(cell) } }}>
            <title>{[label, dead ? '死定点' : red ? '待修' : '', p?.face, p?.defect, p?.note, spotSummary(p?.spots, projection)].filter(Boolean).join(' ')}</title>
            <rect x={-hit} y={-hit} width={2 * hit} height={2 * hit} fill="transparent"/>
            {marked && <rect data-selection="" x={-hit} y={-hit} width={2 * hit} height={2 * hit} rx="7" fill="#ffe999" stroke="#d67700" strokeWidth="3"/>}
            {!cell.number ? <circle r={r - 3} stroke="#7391a7" strokeDasharray="3 3" fill="#e1e9ed"/> :
              layout.shape === 'square' ? <rect x={-r} y={-r} width={2 * r} height={2 * r} fill={color} stroke={stroke} strokeWidth="2"/> :
                <circle r={r} fill={largeRing && red ? '#ffb4b9' : color} stroke={stroke} strokeWidth={largeRing && red ? 4 : 2}/>}
            {layout.shape === 'ring' && !!cell.number && <>
              <circle r={r * .78} fill="none" stroke={dead || (red && !largeRing) ? 'white' : stroke}
                strokeOpacity={largeRing ? .6 : 1} strokeDasharray={largeRing ? '4 3' : undefined}/>
              {largeRing && <circle r={r * .56} fill={dead ? color : 'white'} stroke={stroke} strokeWidth={red ? 3 : 1.5}/>}
            </>}
            <text y={dead ? 0 : 5} fontSize={dead ? 19 : cell.number > 999 ? 11 : Math.max(14, r * .3)} fontWeight="700" fill={dead || (red && !largeRing) ? 'white' : red ? stroke : '#17466d'}>{dead ? '×' : cell.number || '＋'}</text>
            {dead && <text y="12" fill="white" fontSize="11">{cell.number}</text>}
            {heat && !!p?.repairs && <g transform={`translate(${r - 19} ${19 - r})`}><rect x="4" y="-24" width="22" height="15" rx="5" fill="#b6edcc" stroke="#479b69"/>
              <text x="15" y="-13" fontSize="11" fontWeight="600" fill="#125633">{p.repairs}</text></g>}
            {!!cell.number && (p?.status !== 'OPEN_REPAIR' || red) && p?.spots?.map(s =>
              <circle key={s.id} data-spot={s.id} cx={projection.x(s.x) * r} cy={projection.y(s.y) * r}
                r={Math.max(3, r * .082)} stroke="white" strokeWidth={r > 40 ? 2.4 : 1.4} fill="#e0001c"/>)}
          </g>
        })}
      </svg>
    </div>
    <div className="cad-legend">{editing ? '点孔设为空位 · 点虚线圈恢复' : '红色 待修 × 死定点 金框 选中或定位'} 双指缩放 · 拖动平移</div>
    {located && !editing && <Button block onClick={() => pick(cells.find(c => c.code === located)!)}>{located} · {cells.find(c => c.code === located)?.label}{onPick ? ' 选择此孔' : ''}</Button>}
  </div>
}
