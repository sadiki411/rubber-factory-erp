import type { ProductSpecification, QualityEmployee } from '../types'

export const inspectionModeLabels: Record<NonNullable<ProductSpecification['default_inspection_mode']>, string> = {
  UNSET: '待定',
  MANUAL: '人工检',
  MACHINE: '品检机',
}

export const shiftFields = [
  ['work_start_time', '上班', '07:30'],
  ['work_end_time', '下班', '19:30'],
  ['lunch_start_time', '午休开始', '12:00'],
  ['lunch_end_time', '午休结束', '13:00'],
] as const

export function shiftTimes(employee?: Partial<QualityEmployee>) {
  return shiftFields.map(([key, , fallback]) => employee?.[key]?.slice(0, 5) || fallback)
}

export function shiftText(employee: QualityEmployee) {
  const [start, end, lunch, resume] = shiftTimes(employee)
  return `${start}–${end} · 午休 ${lunch}–${resume}`
}
