import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { apiFetch } from '../api/client'
import { beijingTime, customers, duration, quantity, stages, statusNames, steps } from './format'
import { SearchBar } from './SearchBar'
import { searchSources, type Search } from './search'
import type { AuditEvent, Customer, CustomerFilter, Metric, Report, Step } from './types'
import { denied } from './useDispatch'
import './report.css'

const sections = {
  orders: ['整单良率', '整单综合时效与良率'],
  products: ['整产品', '整产品综合时效'],
  manual: ['个人时效', '品检员个人时效'],
  machine: ['品检机', '品检机单品时效'],
}
const labels: Record<string, string> = {
  source_label: '任务', employee_name: '员工', process: '工序', stage: '去向', status: '状态',
  started_at: '开始', ended_at: '结束', overtime: '加班', auto_paused: '下班自动暂停', notes: '备注',
  pack_count: '包数', pieces_per_pack_snapshot: '每包件数', output_pieces: '填报产出件数',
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
  return Object.entries(labels).filter(([key]) => key in data && data[key] != null)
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
  const team = byOrder || section === 'products'
  return <article className="dp-box dp-metric">
    <h3>{row.employee_name && section === 'manual' && <>{row.employee_name}
      {sameName && row.employee_no && '（' + row.employee_no + '）'} · </>}{row.specification} / {row.material}</h3>
    <small>{customers[row.customer]}{byOrder && (row.order_no
      ? ' · ' + row.order_no + ' / ' + row.item_no : ' · 无单作业')}</small>
    <dl>
      <dt className="dp-rate">{team ? '综合时效' : byMachine ? '机检时效' : '个人时效'}</dt>
      <dd className="dp-rate">{row.per_hour == null ? '未登记' : quantity(Number(row.per_hour)) + ' 件/小时'}</dd>
      <dt>{byMachine ? '机检用时' : '人工合计'}</dt><dd>{row.total_seconds ? duration(row.total_seconds) : '无有效工时'}</dd>
      <dt>{team ? '团队产出' : byMachine ? '净交付' : '个人产出'}</dt><dd>{row.output == null ? '未登记' : quantity(row.output) + ' 件'}</dd>
      {byOrder && <><dt>{row.combined ? '合并组良率' : '整单良率'}</dt><dd>{row.yield_percent == null ? '暂无结果' : row.yield_percent + '%'}</dd></>}
    </dl>
    {!byMachine && <div className="dp-hours">{(Object.keys(steps) as Step[]).map(step =>
      (step !== 'MACHINE' || byOrder) && <span key={step}>{steps[step]} <b>{row.seconds[step] ? duration(row.seconds[step]) : '—'}</b></span>)}</div>}
    {row.note && <small>{row.note}</small>}
  </article>
}

export function DispatchReport({ customer = 'AC' }: { customer?: CustomerFilter }) {
  const [section, setSection] = useState<keyof Report>('orders')
  const [filter, setFilter] = useState<Search>({})
  const query = useQuery({
    queryKey: ['dispatch', 'management', 'report'],
    queryFn: ({ signal }) => apiFetch<Report>('/api/dispatch/report/', { signal }),
    retry: false,
    refetchOnWindowFocus: true,
  })
  if (query.error) return <p role="alert">{denied(query.error) ? '没有查看权限' : query.error.message}</p>
  if (!query.data) return <p>正在核对工时与交付…</p>
  const visible: Customer[] = customer === 'AC' ? ['A', 'C'] : [customer]
  const all = (query.data[section] ?? []).filter(row => visible.includes(row.customer))
  const rows = searchSources(all, filter)
  const owners = new Map<string, number | null>()
  const duplicates = new Set<string>()
  if (section === 'manual') for (const row of all) {
    const name = row.employee_name
    if (owners.has(name) && owners.get(name) !== row.employee_id) duplicates.add(name)
    owners.set(name, row.employee_id)
  }
  return <section>
    <div className="dp-options dp-tabs dp-report-tabs">{(Object.keys(sections) as (keyof Report)[]).map(k =>
      <button key={k} aria-pressed={section === k} onClick={() => setSection(k)}>{sections[k][0]}</button>)}</div>
    <h2>{sections[section][1]}</h2>
    <SearchBar sources={all} query={filter} change={setFilter} />
    <p>{section === 'orders' ? '团队产出 ÷ 全员有效工时。良率沿用完工订单或合并生产组的结果。'
      : section === 'products' ? '同客户、同产品的各项次产出合计 ÷ 全员有效工时。含机检的项次另列。'
      : section === 'manual' ? '本人可确认的产出 ÷ 本人该产品有效工时。多人共包不均摊。'
      : '机检项次净交付 ÷ 机检工时。'}</p>
    <p className="dp-callout">按累计记录计算，历史工时未补齐时仅供参考。</p>
    {!rows.length && <p>{all.length ? '没有符合条件的记录，请清空后重选。' : '暂无记录'}</p>}
    {visible.map(client => {
      const group = rows.filter(row => row.customer === client)
      return group.length > 0 && <section key={client} aria-label={customers[client]}>
        <h2>{customers[client]} <span>· {group.length} 条</span></h2>
        <div className="dp-grid">{group.map((row, i) =>
          <MetricCard key={i} row={row} section={section} sameName={duplicates.has(row.employee_name)} />)}</div>
      </section>
    })}
  </section>
}
