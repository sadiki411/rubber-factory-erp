export type Step = 'WHOLE' | 'CHECK' | 'TRIM' | 'REWORK' | 'MACHINE'
export type Stage = 'WHOLE' | 'CHOOSE' | 'MANUAL' | 'MACHINE' | 'SKIP' | 'DONE'
export type Customer = 'A' | 'B' | 'C'
export type CustomerFilter = Customer | 'AC'
export type Employee = { id: number; name: string; employee_no?: string; work_end_time?: string }

export interface Source {
  key: string
  group: 'DONE' | 'LIVE' | 'RETURN' | 'PRODUCT'
  queue: boolean
  archived?: boolean
  customer: Customer
  product_id: number
  order_id: number | null
  run_id: number | null
  return_id: number | null
  piece_return_id: number | null
  order_no: string
  item_no: string
  return_no: string
  specification: string
  material: string
  photo: string
  whole_mold: 'REQUIRED' | 'UNKNOWN' | 'NOT_REQUIRED'
  mode: 'MANUAL' | 'MACHINE' | 'UNSET'
  completed_at: string | null
  molds: number | null
  pieces: number | null
  pieces_per_pack?: number | null
  combined?: boolean
  stage: Stage
  version: number
}

export interface WorkLog {
  id: number
  version: number
  source: Source
  temporary: boolean
  employee_id: number | null
  employee_name: string
  process: Step
  started_at: string
  ended_at: string | null
  status: 'ACTIVE' | 'PAUSED' | 'DONE' | 'VOID'
  effective_seconds: number
  notes: string
  overtime: boolean
  auto_paused: boolean
  machine_pending?: boolean
  pause_pending?: boolean
  pause_superseded?: boolean
  pack_count?: number | null
  pieces_per_pack_snapshot?: number | null
  output_pieces?: number | null
}

export interface Board {
  now: string
  employees: Employee[]
  sources: Source[]
  logs: WorkLog[]
}

export type Output = { pack_count?: number | null; output_pieces?: number | null; expected_pieces_per_pack?: number }
export type Command =
  | { action: 'route'; source_key: string; version: number; stage: Stage | 'RESET' }
  | { action: 'start'; source_key: string; version: number; employee_id?: number | null; employee_ids?: number[]; process: Step; temporary?: boolean; overtime?: boolean }
  | { action: 'resume' | 'reopen'; log_id: number; version: number; overtime?: boolean }
  | { action: 'pause' | 'void' | 'restore'; log_id: number; version: number }
  | ({ action: 'finish'; log_id: number; version: number } & Output)
  | ({ action: 'edit'; log_id: number; version: number; employee_id: number | null; process: Step; source_key: string;
      started_at: string; ended_at: string | null; overtime: boolean; notes: string } & Output)

export interface Reply {
  log_id: number | null
  log_ids?: number[]
  auto_paused?: boolean
  stage: Stage
  source_key: string
}

export type Send = (command: Command, message: string) => void

export interface Metric {
  customer: Customer
  order_id: number | null
  order_no: string
  item_no: string
  product_id: number
  specification: string
  material: string
  employee_id: number | null
  employee_name: string
  employee_no?: string
  seconds: Record<Step, number>
  total_seconds: number
  output: number | null
  per_hour: number | null
  note: string
  yield_percent: string | null
  combined: boolean
}

export interface Report {
  orders: Metric[]
  products: Metric[]
  manual: Metric[]
  machine: Metric[]
}

export interface AuditEvent {
  at: string
  action: string
  actor: string
  source_label: string
  before: Record<string, unknown>
  after: Record<string, unknown>
}
