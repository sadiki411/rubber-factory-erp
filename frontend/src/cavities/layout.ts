import { apiFetch } from '../api/client'

export const kinds = { grid: '标准齐排', offset: '梅花交错排', double: '一行双排 · 齐排分组', 'double-offset': '一行双排 · 交错分组' }
export const shapes = { circle: '圆孔', ring: '圆环', square: '方孔' }
export const faces = ['下模', '上模', '都有', '待查']
export const defects = ['毛边厚', '崩口', '缺胶', '拉伤', '脏污积垢', '尺寸偏', '包风排气', '其他']
export interface Layout {
  row_order?: 'bottom-up' | 'top-down'
  offset_first?: boolean
  kind: keyof typeof kinds
  rows: number
  columns: number
  even_columns: number
  overrides: Record<string, number>
  hidden: string[]
  shape: keyof typeof shapes
  width: number | null
  height: number | null
  hinge: string
  stamp: string
}
export const initialLayout: Layout = {
  kind: 'grid', rows: 8, columns: 10, even_columns: 9, overrides: {}, hidden: [],
  shape: 'circle', width: null, height: null, hinge: '后', stamp: '', row_order: 'bottom-up',
}
export const presets = [1, 4, 9, 16, 25]
export function presetLayout(total: number | null, base = initialLayout): Layout {
  if (!total || !presets.includes(total)) return base
  const n = Math.sqrt(total)
  return { ...initialLayout, rows: n, columns: n, shape: 'ring', width: base.width, height: base.height, stamp: base.stamp }
}
export interface Spot {
  id: string
  x: number
  y: number
  zone: '内圈' | '中径' | '外圈' | '内侧' | '中心' | '外侧'
  note: string
}
export interface Point {
  spots?: Spot[]
  code: string
  status: 'OPEN_REPAIR' | 'DEAD_CAVITY' | 'FIXED' | 'CLEAR'
  face: string
  defect: string
  note: string
  method: string
  repairs: number
  number?: number
}
export interface Diagram {
  mold_id: number
  asset_code: string
  default_cavities: number | null
  layout: Layout | null
  revision: number
  points: Point[]
  admin: boolean
  writable: boolean
  repair_confirmation?: string
}
export interface HistoryEntry {
  id: number
  code: string
  action: string
  actor: string
  created_at: string
  before: Partial<Point>
  after: Partial<Point> & { points?: Point[]; run_id?: number; layout?: Layout; default?: number; remapped_rows?: Record<string, number> }
}
export const cavityApi = {
  read: (id: number, mount = false) => apiFetch<Diagram>(`/api/molds/${id}/cavities/${mount ? '?mount=1' : ''}`, { cache: 'no-store' }),
  save: (id: number, data: object) => apiFetch<Diagram>(`/api/molds/${id}/cavities/`, { method: 'POST', body: JSON.stringify(data) }),
  history: (id: number, code: string) => apiFetch<{ events: HistoryEntry[] }>(`/api/molds/${id}/cavities/?history=1&code=${encodeURIComponent(code)}`),
}

export type Perspective = 'lower' | 'upper' | 'mirror'

// Reflections are their own inverse. Use full extents for drawing coordinates,
// and zero extents for vectors relative to the cavity centre in either direction.
export function viewTransform(layout: Layout, view: Perspective) {
  const side = layout.hinge === '左' || layout.hinge === '右'
  const flipX = view === 'mirror' || (view === 'upper' && side)
  const flipY = view === 'upper' && !side
  const x = (value: number, width = 0) => flipX ? width - value : value
  const y = (value: number, height = 0) => flipY ? height - value : value
  const title = view === 'lower' ? '下模视图' : view === 'mirror' ? '左右镜像 · 手动对照' :
    `上模掀开视图 · ${flipY ? '上下翻转对照（左右不变）' : '左右翻转对照（上下不变）'}`
  const front = layout.hinge === '前'
  const back = layout.hinge === '后' || !layout.hinge
  const top = flipY ? front ? '活页孔侧（与下模相连）' : '外侧（原操作员前侧 · 翻至远端）' :
    (back ? '活页孔侧 · ' : front ? '外侧 · ' : '') + '机台后侧(上)'
  const bottom = flipY ? front ? '外侧（原机台后侧 · 翻至近端）' : '活页孔侧（与下模相连）' :
    (front ? '活页孔侧 · ' : back ? '外侧 · ' : '') + '操作员前侧(下)'
  const left = layout.hinge === '左' ? '左 · 活页孔侧' : '左'
  const right = layout.hinge === '右' ? '右 · 活页孔侧' : '右'
  return { x, y, flipX, flipY, title, top, bottom, left: flipX ? right : left, right: flipX ? left : right }
}
export type Projection = ReturnType<typeof viewTransform>
export function zoneAt(x: number, y: number): Spot['zone'] {
  const r = Math.hypot(x, y)
  return r < .66 ? '内圈' : r <= .88 ? '中径' : '外圈'
}
export function spotLabel(spot: Spot, view: Projection) {
  const angle = Math.atan2(view.x(spot.x), -view.y(spot.y))
  const hour = (Math.round(angle * 6 / Math.PI) + 12) % 12 || 12
  return `${spot.x || spot.y ? hour + '点' : '中心'} · ${spot.zone}`
}
export function spotSummary(spots: Spot[] | undefined, view: Projection) {
  return spots?.map(s => [spotLabel(s, view), s.note].filter(Boolean).join(' ')).join('、')
}

export function reverseCode(code: string, count: number) {
  return code.replace(/^R(\d+)/, (_, row) => 'R' + (count + 1 - Number(row)))
}
export function reverseExceptions(layout: Layout, count: number): Layout {
  return {
    ...layout,
    hidden: layout.hidden.map(code => reverseCode(code, count)),
    overrides: Object.fromEntries(Object.entries(layout.overrides).map(([r, n]) => [count + 1 - Number(r), n])),
    offset_first: layout.kind.endsWith('offset') && (!!layout.offset_first !== (count % 2 === 0)),
  }
}

const sizes = [[220, 92], [156, 62], [116, 46], [92, 36], [76, 29], [54, 19]]
export function rowsOf(layout: Layout) {
  const grouped = layout.kind.startsWith('double')
  const offset = layout.kind.endsWith('offset')
  const bottomUp = layout.row_order === 'bottom-up'
  const length = layout.rows * (grouped ? 2 : 1)
  const pair = bottomUp ? ['外', '里'] : ['上', '下']
  const rows = Array.from({ length }, (_, index) => {
    const even = index % 2 === 1
    const shifted = offset && (even !== !!layout.offset_first)
    const base = offset && even ? layout.even_columns : layout.columns
    return {
      row: index + 1, base, count: layout.overrides[index + 1] ?? base, shifted,
      label: grouped ? `第${Math.floor(index / 2) + 1}大行-${pair[index % 2]}` : `${index + 1}排`,
    }
  })
  const dimension = Math.max(length, ...rows.map(r => r.count))
  const [pitch, radius] = sizes[Math.min(6, dimension) - 1]
  return rows.map((row, index) => {
    const i = bottomUp ? length - 1 - index : index
    const dy = grouped ? Math.floor(i / 2) * 130 + (i % 2) * 48 : i * (offset ? 48 : 54)
    return { ...row, pitch, radius, y: 112 + radius + dy * pitch / 54 }
  })
}

export function geometry(layout: Layout) {
  const rows = rowsOf(layout)
  const grouped = layout.kind.startsWith('double')
  const hidden = new Set(layout.hidden)
  const { pitch, radius } = rows[0]
  const span = Math.max(...rows.map(row => row.count + (row.shifted ? 0.5 : 0))) * pitch
  const width = Math.max(480, span + (grouped ? 288 : 200))
  const height = rows[0].y + rows.at(-1)!.y
  const x0 = (width - span + pitch) / 2
  let total = 0
  const cells = rows.flatMap(row => Array.from({ length: row.count }, (_, i) => {
    const code = `R${row.row}-C${i + 1}`
    return {
      code, label: `${row.label} · ${i + 1}号`, row: row.row, column: i + 1,
      x: x0 + (i + (row.shifted ? 0.5 : 0)) * pitch, y: row.y,
      number: hidden.has(code) ? 0 : ++total,
    }
  }))
  return { cells, width, height, total, rows, x0, radius }
}
export type Cell = ReturnType<typeof geometry>['cells'][number]
export function matchesFace(point: Point, face: string) {
  return point.status === 'OPEN_REPAIR' && (!face || point.face === '都有' || point.face === face)
}
export function findCell(cells: Cell[], input: string) {
  const q = input.toUpperCase().replace(/[\s·第]/g, '').replace('行-', '行')
  return cells.find(c => c.number && (c.code === q || String(c.number) === q || c.label.replace(/第| · |-/g, '') === q))
}
export function activePoints(data: Diagram) {
  const points = new Map(data.points.map(p => [p.code, p]))
  const diagram = data.layout && geometry(data.layout)
  const open = (diagram?.cells ?? []).flatMap(c => {
    const point = points.get(c.code)
    return point?.status === 'OPEN_REPAIR' ? [{ ...point, number: c.number }] : []
  })
  const dead = data.points.filter(p => p.status === 'DEAD_CAVITY').length
  return { open, dead, effective: (diagram?.total ?? 0) - dead }
}
