import { apiFetch } from './client'

export type SupplyType = 'UNKNOWN' | 'NORMAL' | 'SUPPLEMENT'
export type PriceRow = {
  month: string
  code: string
  project: string
  spec: string
  material: string
  customer: string
  supply_type: SupplyType
  product_id: number | null
  price: string | null
  previous_price: string | null
  previous_month: string | null
  quantity: number
  source_rows: number[]
  order_ids: number[]
  status: 'NEW' | 'CHANGED' | 'DUPLICATE' | 'CONFLICT' | 'SAVED'
  reason: string
  imported_by: string
  imported_at: string
  batch_id: number | null
}

export type PriceResult = {
  rows: PriceRow[]
  token: string
  scoped: boolean
  counts: Record<'new' | 'changed' | 'duplicate' | 'conflict' | 'products' | 'lines' | 'eligible', number>
  batch_id: number | null
  created: number
  verified: number
}

export type PriceFiles = {
  files: File[]
  scope?: File
  supply: SupplyType
}

const endpoint = '/api/orders/settlement-prices/'

export function readPrices(filter: { product_id?: number, batch_id?: number }, signal: AbortSignal) {
  const params = new URLSearchParams()
  if (filter.product_id) params.set('product_id', String(filter.product_id))
  if (filter.batch_id) params.set('batch_id', String(filter.batch_id))
  return apiFetch<{ rows: PriceRow[] }>(endpoint + (params.size ? '?' + params : ''), { signal, cache: 'no-store' })
}

// Submit the same originals twice. Only the server may derive rows and determine the write set.
export function submitPrices({ files, scope, supply }: PriceFiles, signal: AbortSignal, token?: string) {
  const body = new FormData()
  for (const file of files) body.append('files', file)
  if (scope) body.append('scope', scope)
  body.set('supply_type', scope ? 'UNKNOWN' : supply)
  if (token) body.set('token', token)
  return apiFetch<PriceResult>(endpoint + (token ? 'confirm/' : 'preview/'), {
    method: 'POST', body, cache: 'no-store', signal,
  })
}

export function matchesBatch(expected: PriceRow[], actual: PriceRow[], batchId: number) {
  const key = (row: PriceRow) => JSON.stringify([
    row.product_id, row.customer, row.month, row.code, row.project, row.spec, row.material,
    row.supply_type, row.price, row.quantity, row.source_rows, row.order_ids,
  ])
  const wanted = new Set(expected.map(key))
  return expected.length > 0 && actual.length === expected.length &&
    actual.every(row => row.status === 'SAVED' && row.batch_id === batchId && wanted.delete(key(row))) && wanted.size === 0
}
