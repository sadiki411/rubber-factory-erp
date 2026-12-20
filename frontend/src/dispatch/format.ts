import type { Board, Customer, Source, Step, Stage } from './types'

// The shift date is a Beijing date even if the tablet is configured in another zone.
export function beijingInput(value?: string | null) {
  if (!value) return ''
  const utc = Date.parse(value)
  return Number.isFinite(utc) ? new Date(utc + 8 * 3600_000).toISOString().slice(0, 19) : ''
}

export function beijingTime(value?: string | null) {
  const stamp = beijingInput(value)
  return stamp ? stamp.slice(5, 16).replace('T', ' ') : '时间未登记'
}

export function quantity(value?: number | null) {
  return value == null ? '未登记' : value.toLocaleString('zh-CN')
}

export function employeeLabels(board: Board): Board {
  const employees = board.employees.map(e => board.employees.some(o => o.id !== e.id && o.name === e.name)
    ? { ...e, name: e.name + ' · ' + (e.employee_no || '#' + e.id) } : e)
  const names = new Map(employees.map(e => [e.id, e.name]))
  const logs = board.logs.map(log => ({ ...log, employee_name: names.get(log.employee_id!) || log.employee_name }))
  return { ...board, employees, logs }
}

export const customers: Record<Customer, string> = { A: '翔邦', B: '华橡', C: '艾斯霖' }
export const steps: Record<Step, string> = { WHOLE: '看整模', CHECK: '初检', TRIM: '修边', REWORK: '返工', MACHINE: '品检机' }
export const stages: Record<Stage, string> = {
  WHOLE: '待看整模', CHOOSE: '待选去向', MANUAL: '人工品检', MACHINE: '品检机', DONE: '已完成', SKIP: '已免返工',
}
export const statusNames = { ACTIVE: '进行中', PAUSED: '已暂停', DONE: '已完工', VOID: '已撤回' }

export function sourceParts(s: Source) {
  return [customers[s.customer], s.order_no && s.order_no + ' / ' + s.item_no, s.run_id && '生产任务 #' + s.run_id, s.return_no]
    .filter(Boolean)
}

export function sourceLabel(s: Source) {
  return sourceParts(s).join(' · ')
}

export function duration(seconds?: number | null) {
  if (seconds == null) return '未登记'
  if (seconds < 60) return seconds + ' 秒'
  const h = Math.floor(seconds / 3600)
  return (h ? h + ' 小时 ' : '') + Math.floor(seconds % 3600 / 60) + ' 分'
}
