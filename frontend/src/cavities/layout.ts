import { apiFetch } from '../api/client'

export const kinds = { grid: '标准齐排', offset: '梅花交错排', double: '一行双排 · 齐排分组', 'double-offset': '一行双排 · 交错分组' }
export const shapes = { circle: '圆孔', ring: '圆环', square: '方孔' }
export const faces = ['下模', '上模', '都有', '待查']
export const defects = ['毛边厚', '崩口', '缺胶', '拉伤', '脏污积垢', '尺寸偏', '包风排气', '其他']
export interface Layout {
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
  shape: 'circle', width: null, height: null, hinge: '', stamp: '',
}
export interface Point {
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
  after: Partial<Point> & { points?: Point[]; run_id?: number; layout?: Layout; default?: number }
}
export const cavityApi = {
  read: (id: number, mount = false) => apiFetch<Diagram>(`/api/molds/${id}/cavities/${mount ? '?mount=1' : ''}`, { cache: 'no-store' }),
  save: (id: number, data: object) => apiFetch<Diagram>(`/api/molds/${id}/cavities/`, { method: 'POST', body: JSON.stringify(data) }),
  history: (id: number, code: string) => apiFetch<{ events: HistoryEntry[] }>(`/api/molds/${id}/cavities/?history=1&code=${encodeURIComponent(code)}`),
}

export function rowsOf(layout: Layout) {
  const grouped = layout.kind.startsWith('double')
  const offset = layout.kind.endsWith('offset')
  return Array.from({ length: layout.rows * (grouped ? 2 : 1) }, (_, index) => {
    const shifted = offset && index % 2 === 1
    const base = shifted ? layout.even_columns : layout.columns
    return {
      row: index + 1, base, count: layout.overrides[index + 1] ?? base, shifted,
      label: grouped ? `第${Math.floor(index / 2) + 1}大行-${index % 2 ? '下' : '上'}` : `${index + 1}排`,
      y: grouped ? Math.floor(index / 2) * 130 + (index % 2) * 48 : index * (offset ? 48 : 54),
    }
  })
}

export function geometry(layout: Layout) {
  const rows = rowsOf(layout)
  const grouped = layout.kind.startsWith('double')
  const hidden = new Set(layout.hidden)
  const span = Math.max(...rows.map(row => row.count + (row.shifted ? 0.5 : 0))) * 54
  const width = Math.max(480, span + (grouped ? 288 : 200))
  const height = rows.at(-1)!.y + 262
  const x0 = (width - span) / 2 + 27
  let total = 0
  const cells = rows.flatMap(row => Array.from({ length: row.count }, (_, i) => {
    const code = `R${row.row}-C${i + 1}`
    return {
      code, label: `${row.label} · ${i + 1}号`, row: row.row, column: i + 1,
      x: x0 + (i + (row.shifted ? 0.5 : 0)) * 54, y: row.y + 131,
      number: hidden.has(code) ? 0 : ++total,
    }
  }))
  return { cells, width, height, total, rows, x0 }
}
export type Cell = ReturnType<typeof geometry>['cells'][number]
export function matchesFace(point: Point, face: string) {
  return point.status === 'OPEN_REPAIR' && (!face || point.face === '都有' || point.face === face)
}
export function findCell(cells: Cell[], input: string) {
  const q = input.toUpperCase().replace(/\s/g, '')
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
