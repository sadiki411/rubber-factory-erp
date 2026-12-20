import type { Source } from './types'

export type Field = 'specification' | 'material'
export type ProductName = Pick<Source, Field>
export type Search = Partial<Record<Field, { text: string; exact: boolean }>>

function score(value: string, term?: Search[Field]) {
  const query = term?.text.trim().toUpperCase()
  if (!query) return 0
  const actual = value.trim().toUpperCase()
  if (actual === query) return 0
  if (term?.exact) return -1
  return actual.startsWith(query) ? 1 : actual.includes(query) ? 2 : -1
}

function matches(s: ProductName, query: Search) {
  const spec = score(s.specification, query.specification)
  const material = score(s.material, query.material)
  return spec < 0 || material < 0 ? -1 : spec * 3 + material
}

export function searchSources<T extends ProductName | { source: ProductName }>(rows: T[], query: Search) {
  if (!query.specification?.text.trim() && !query.material?.text.trim()) return rows
  return rows.map(row => ({ row, rank: matches('source' in row ? row.source : row, query) }))
    .filter(item => item.rank >= 0).sort((a, b) => a.rank - b.rank).map(item => item.row)
}

export function choices(rows: ProductName[], field: Field, query: Search) {
  const other = field === 'material' ? 'specification' : 'material'
  const values = rows.filter(s => score(s[other], query[other]) >= 0).map(s => s[field].trim()).filter(Boolean)
  return Array.from(new Set(values)).sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
}
