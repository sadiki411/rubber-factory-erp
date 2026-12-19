import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { apiFetch } from '../api/client'
import { beijingTime, customers, duration, quantity, stages, statusNames, steps } from './format'
import type { AuditEvent, Metric, Report, Step } from './types'
import { denied } from './useDispatch'

const sections = { orders: '整单与良率', manual: '翔邦人工', machine: '品检机' }
const labels: Record<string, string> = {
  source_label: '任务', employee_name: '员工', process: '工序', stage: '去向', status: '状态',
  started_at: '开始', ended_at: '结束', overtime: '加班', auto_paused: '下班自动暂停', notes: '备注',
}
const actions: Record<string, string> = {
  start: '开始', pause: '暂停', resume: '继续', reopen: '重开', void: '撤回', restore: '恢复',
  finish: '完工', edit: '更正', route: '改去向', shift_end: '下班暂停', switch: '换活',
  undo_switch: '撤回换活', route_pause: '分流暂停', finish_stage: '工序完成', undo_stage: '恢复去向',
  restore_switch: '恢复换活',
}

const fieldNames: Record<string, Record<string, string>> = { process: steps, stage: stages, status: statusNames }

function eventValue(key: string, value: unknown) {
  if (value == null || value === '') return '—'
  if (key === 'started_at' || key === 'ended_at') return beijingTime(String(value))
  if (fieldNames[key]) return fieldNames[key][String(value)] || '待核'
  if (typeof value === 'boolean') return value ? '是' : '否'
  return String(value)
}

function eventText(data: AuditEvent['before']) {
  return Object.entries(labels).filter(([key]) => key in data)
    .map(([key, label]) => label + ' ' + eventValue(key, data[key])).join(' · ') || '—'
}

export function DispatchAudit() {
  const query = useQuery({
    queryKey: ['dispatch', 'management', 'audit'],
    queryFn: ({ signal }) => apiFetch<{ events: AuditEvent[] }>('/api/dispatch/audit/', { signal }),
    retry: false,
  })
  if (query.error) return <p role="alert">{denied(query.error) ? '没有查看权限' : query.error.message}</p>
  if (!query.data) return <p>正在读取操作记录…</p>
  return <div className="dp-records">
    {!query.data.events.length && <p>暂无操作记录</p>}
    {!!query.data.events.length && <p>员工姓名取自当前档案，时间按北京时间显示。</p>}
    {query.data.events.map((event, i) => <details key={i} className="dp-box">
      <summary>{beijingTime(event.at)} · {actions[event.action.toLowerCase()] || '操作记录'}
        {' · '}{event.actor} · {event.source_label || '原任务待核'}</summary>
      <p>操作前 · {eventText(event.before)}</p>
      <p>操作后 · {eventText(event.after)}</p>
    </details>)}
  </div>
}

function MetricCard({ row, section, sameName }: { row: Metric; section: keyof Report; sameName: boolean }) {
  const byOrder = section === 'orders'
  const byMachine = section === 'machine'
  return <article className="dp-box dp-metric">
    <h3>{row.employee_name && section === 'manual' && <>{row.employee_name}
      {sameName && row.employee_no && '（' + row.employee_no + '）'} · </>}{row.specification} / {row.material}</h3>
    <p>{customers[row.customer]} {byOrder && (row.order_no ? row.order_no + ' / ' + row.item_no : '临时作业 · 未关联订单')}</p>
    <dl>
      <dt>{byMachine ? '机检用时' : '人工合计'}</dt><dd>{row.total_seconds ? duration(row.total_seconds) : '无有效工时'}</dd>
      <dt>{byOrder && row.customer === 'C' ? '团队产出' : '有效出货'}</dt><dd>{row.output == null ? '未登记' : quantity(row.output) + ' 件'}</dd>
      {(!byOrder || row.customer === 'C') && <><dt>{byOrder ? '团队时效' : '单品时效'}</dt>
        <dd>{row.per_hour == null ? '未登记' : quantity(Number(row.per_hour)) + ' 件/小时'}</dd></>}
      {byOrder && <><dt>{row.combined ? '合并组良率' : '整单良率'}</dt><dd>{row.yield_percent == null ? '暂无结果' : row.yield_percent + '%'}</dd></>}
    </dl>
    {!byMachine && <div className="dp-hours">{(Object.keys(steps) as Step[]).map(step =>
      (step !== 'MACHINE' || byOrder) && <span key={step}>{steps[step]} <b>{row.seconds[step] ? duration(row.seconds[step]) : '—'}</b></span>)}</div>}
    {row.note && <small>{row.note}</small>}
  </article>
}

export function DispatchReport() {
  const [section, setSection] = useState<keyof Report>('orders')
  const query = useQuery({
    queryKey: ['dispatch', 'management', 'report'],
    queryFn: ({ signal }) => apiFetch<Report>('/api/dispatch/report/', { signal }),
    retry: false,
    refetchOnWindowFocus: true,
  })
  if (query.error) return <p role="alert">{denied(query.error) ? '没有查看权限' : query.error.message}</p>
  if (!query.data) return <p>正在核对工时与交付…</p>
  const rows = query.data[section]
  const owners = new Map<string, number | null>()
  const duplicates = new Set<string>()
  if (section === 'manual') for (const row of rows) {
    const name = row.employee_name
    if (owners.has(name) && owners.get(name) !== row.employee_id) duplicates.add(name)
    owners.set(name, row.employee_id)
  }
  return <section>
    <div className="dp-options dp-tabs dp-report-tabs">{(Object.keys(sections) as (keyof Report)[]).map(k =>
      <button key={k} aria-pressed={section === k} onClick={() => setSection(k)}>{sections[k]}</button>)}</div>
    <p className="dp-callout">时效按整单累计，历史工时未补齐时仅供参考。</p>
    <p>{section === 'orders'
      ? '艾斯霖按团队计算。良率沿用完工订单或合并生产组的结果，合并组只看一次。'
      : section === 'manual' ? '按品检员和产品汇总，协作中未分清的出货量不均摊。' : '按客户和产品单独统计机检用时。'}</p>
    {!rows.length && <p>暂无记录</p>}
    <div className="dp-grid">{rows.map((row, i) =>
      <MetricCard key={i} row={row} section={section} sameName={duplicates.has(row.employee_name)} />)}</div>
  </section>
}
