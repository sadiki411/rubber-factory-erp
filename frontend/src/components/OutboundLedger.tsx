import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Checkbox, DatePicker, Drawer, Empty, Input, InputNumber, Pagination, Select, Space, Spin, Tag } from 'antd'
import { HistoryOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { apiFetch, orderApi, productSpecificationApi, qualityApi, toList } from '../api/client'
import type { ApiList } from '../types'
import './OutboundLedger.css'

type Source = { line_id: number; quantity: number; outbound_no: string }
type Recorded = { reference: string; shipment_no: string; shipment_date: string; issue_id?: number; sources: Source[] }
type Receipt = { request_id: string; packages: Recorded[] }
type Row = {
  line_id: number; outbound_no: string; date: string; product_id: number | null; product_code: string
  specification: string; material: string; container_code: string; location: string; batch_no: string
  purpose: string; shipment_ref: string; order_id: number | null; order_no: string; item_no: string
  quantity: number; used: number; remaining: number; needs_check: boolean; blocked: string
  uses: Array<{ reference: string; shipment_no: string; quantity: number; shipment_date: string }>
}
type Pack = { reference: string; portions: Record<number, number>; inspection_quantity?: number; qualified_quantity?: number; defective_quantity?: number }
type Kind = 'REQUEST' | 'REPLACEMENT' | 'ORDER'
const url = '/api/inventory/outbounds/'
const formatDay = 'YYYY-MM-DD'
const fields = [['outbound_no', '出库单号'], ['order_no', '订单号'], ['specification', '规格'], ['material', '材质'], ['product_id', '产品档案号']]
const totals = (pack: Pack) => Object.values(pack.portions).reduce((n, q) => n + q, 0)
const errorText = (err: unknown) => err instanceof Error ? err.message : '请刷新核对出库记录'
const text = (s?: string) => s?.trim().toLowerCase()

export function OutboundLedger({ readOnly }: { readOnly: boolean }) {
  const [open, setOpen] = useState(false)
  return <>
    <Button icon={<HistoryOutlined />} onClick={() => setOpen(true)}>出库记录与补货</Button>
    {open && <Ledger readOnly={readOnly} close={() => setOpen(false)} />}
  </>
}

function Ledger({ readOnly, close }: { readOnly: boolean; close: () => void }) {
  const [filter, setFilter] = useState<Record<string, string>>({})
  const [search, setSearch] = useState<Record<string, string>>({})
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Row[]>([])
  const [editing, setEditing] = useState(false)
  const [result, setResult] = useState<Receipt>()
  const params = new URLSearchParams({ ...search, page: String(page), page_size: '12' })
  const ledger = useQuery({
    queryKey: ['inventory', 'outbound-history', params.toString()],
    queryFn: ({ signal }) => apiFetch<ApiList<Row>>(url + 'ledger/?' + params, { signal }),
    retry: false,
  })
  const filterDate = (from: string, to: string) => setFilter({ ...filter, date_from: from, date_to: to })
  const apply = () => {
    setPage(1)
    const next = Object.fromEntries(Object.entries(filter).filter(([, value]) => value.trim()).map(([k, v]) => [k, v.trim()]))
    if (page === 1 && JSON.stringify(next) === JSON.stringify(search)) void ledger.refetch()
    setSearch(next)
  }
  const done = (receipt: Receipt) => {
    setResult(receipt)
    setEditing(false)
    setSelected([])
    void ledger.refetch()
  }
  return <Drawer title={editing ? '登记已发出的实物包' : '出库记录与补货'} open size={920}
    onClose={editing ? undefined : close} mask={{ closable: !editing }} closable={!editing} keyboard={!editing}
    footer={!editing && !readOnly && <div className="ob-footer">
      <span>已选 {selected.length} 行，账面剩余 <b>{selected.reduce((n, r) => n + r.remaining, 0)}</b> 件</span>
      <Space><Button disabled={!selected.length} onClick={() => setSelected([])}>清空选择</Button>
      <Button type="primary" disabled={!selected.length} onClick={() => setEditing(true)}>合包 / 拆包登记</Button></Space>
    </div>}>
    {editing ? <Shipping rows={selected} done={done} back={() => {
      setEditing(false); setSelected([]); void ledger.refetch()
    }} /> : <div className="ob-ledger">
      {result && <Alert showIcon type="success" title="实发已核实，库存未再次扣减" closable
        description={result.packages.map(p => <div key={p.reference}>{p.reference} · {p.shipment_no} · {p.sources.reduce((n, s) => n + s.quantity, 0)} 件{p.issue_id ? ' · 补货事项 #' + p.issue_id : ''}</div>)} />}
      <div className="ob-filters">
        {fields.map(([name, label]) => <Input key={name} placeholder={label} aria-label={'筛选' + label}
          allowClear value={filter[name] || ''} onPressEnter={apply} onChange={e => setFilter({ ...filter, [name]: e.target.value })} />)}
        <DatePicker.RangePicker placeholder={['出库开始日', '结束日']} value={filter.date_from ? [dayjs(filter.date_from), dayjs(filter.date_to)] : null}
          onChange={(_, dates) => filterDate(dates[0], dates[1])} />
        <Space><Button type="primary" onClick={apply}>查询出库</Button><Button onClick={() => {
          setPage(1); setFilter({}); setSearch({}); setSelected([])
        }}>重置</Button></Space>
      </div>
      <div className="ob-muted">按出库时间倒序，每行对应一张出库单里的一个容器。历史单只统计有明确来源的实发，未关联的旧单请先查原始凭据。</div>
      {ledger.isError && <Alert type="error" title={errorText(ledger.error)} />}
      {ledger.isFetching && <Spin />}
      {ledger.isSuccess && !ledger.data.results.length && <Empty description="未查到出库记录，请核对日期和编号" />}
      {ledger.data?.results.map(r => {
        const picked = selected.some(s => s.line_id === r.line_id)
        return <article key={r.line_id} className={'ob-record' + (picked ? ' ob-picked' : '')}>
          <div className="ob-footer">
            <Space wrap>{!readOnly && <Checkbox aria-label={'选择 ' + r.outbound_no + ' ' + r.container_code}
              disabled={!!r.blocked && !picked} checked={picked} onChange={e => setSelected(e.target.checked ? [...selected, r] : selected.filter(s => s.line_id !== r.line_id))} />}
              <b>{r.outbound_no}</b><span>{dayjs(r.date).format('YYYY-MM-DD HH:mm')}</span>
              {r.blocked ? <Tag color={r.remaining ? 'red' : 'green'}>{r.blocked}</Tag> : r.needs_check ? <Tag color="gold">旧实发待核实</Tag> : <Tag color="blue">{r.used ? '部分实发' : '可登记'}</Tag>}
            </Space>
            <span className="ob-numbers">出库 <b>{r.quantity}</b> · 已关联 <b>{r.used}</b> · 账面余 <b>{r.remaining}</b> 件</span>
          </div>
          <div><b>{r.specification} / {r.material}</b> · {r.product_id ? '档案 #' + r.product_id : '未绑档案'} · {r.product_code} · {r.location || '原库位未留存'} · {r.container_code} · 批次 {r.batch_no}</div>
          <div className="ob-muted">{r.order_id ? '订单 ' + r.order_no + ' / ' + (r.item_no || '空项次') : '未挂订单'} · 用途或备注 · {r.purpose || '未填'}{r.shipment_ref && ' · 出货参考号 ' + r.shipment_ref}</div>
          {r.uses.map(u => <div className="ob-trace" key={u.reference}>{u.shipment_date} · 实物凭据 {u.reference} · 出货 {u.shipment_no} · {u.quantity} 件</div>)}
        </article>
      })}
      <Pagination size="small" pageSize={12} total={ledger.data?.count ?? 0} current={page} showSizeChanger={false} onChange={setPage} />
    </div>}
  </Drawer>
}

function Shipping({ rows, done, back }: { rows: Row[]; done: (r: Receipt) => void; back: () => void }) {
  const cache = useQueryClient()
  const first = rows[0]
  const [kind, setKind] = useState<Kind>('REQUEST')
  const [day, setDay] = useState(dayjs().format(formatDay))
  const [backfill, setBackfill] = useState('')
  const [reason, setReason] = useState('')
  const [checked, setChecked] = useState(false)
  const [inspector, setInspector] = useState<number>()
  const [product, setProduct] = useState<number | undefined>(first.product_id ?? undefined)
  const [order, setOrder] = useState<number | undefined>(first.order_id ?? undefined)
  const [customer, setCustomer] = useState('')
  const [project, setProject] = useState('')
  const [requested, setRequested] = useState<number>()
  const [packs, setPacks] = useState<Pack[]>([{ reference: '', portions: Object.fromEntries(rows.map(r => [r.line_id, r.remaining])) }])
  const [locked, setLocked] = useState(false)
  const [requestId] = useState(() => crypto.randomUUID())
  const submitting = useRef(false)
  const recent = day === dayjs().format(formatDay)
  const normal = kind === 'ORDER'
  const legacy = rows.some(r => r.needs_check)
  const employees = useQuery({ queryKey: ['inventory', 'inspectors'], queryFn: async () => toList(await qualityApi.listEmployees({ page_size: 1000 })) })
  const choices = useQuery({ queryKey: ['inventory', 'products', 'for-shipping', first.specification],
    queryFn: async () => toList(await productSpecificationApi.list({ q: first.specification, active: true, page_size: 200 })), enabled: !normal })
  const orders = useQuery({ queryKey: ['inventory', 'orders', 'for-shipping', first.specification],
    queryFn: async () => toList(await orderApi.list({ status: 'OPEN', q: first.specification, page_size: 500 })), enabled: normal })
  const match = (p: { specification?: string; material?: string }) => text(p.specification) === text(first.specification) && text(p.material) === text(first.material)
  const used = (id: number) => packs.reduce((n, p) => n + (p.portions[id] || 0), 0)
  const total = packs.reduce((n, p) => n + totals(p), 0)
  const issue = () => {
    if (rows.some(r => !match(r))) return '只能合并同一规格、同一材质的出库行。'
    if (normal ? !order || !inspector : !product || !reason.trim()) return normal ? '请选择订单项次和实际品检员。' : '请核实产品档案并填写补货原因。'
    if (!day || (!recent && !backfill.trim())) return '请选择实发日期，往日补录请说明原因。'
    if (legacy && !checked) return '旧单或有出货参考号的单据需要核实以往实发。'
    if (rows.some(r => used(r.line_id) > r.remaining)) return '分包数量超过原出库行余量，请调小件数。'
    if (packs.some(p => !p.reference.trim() || !totals(p))) return '请逐包填写唯一实物凭据和实发件数。'
    if (new Set(packs.map(p => text(p.reference))).size < packs.length) return '实物凭据不可重复。'
    if (normal && packs.some(p => p.inspection_quantity === undefined || p.qualified_quantity === undefined || p.defective_quantity === undefined ||
      p.qualified_quantity + p.defective_quantity !== p.inspection_quantity || p.qualified_quantity < totals(p))) return '逐包核实检验、合格、不良和实发件数。'
    return ''
  }
  const update = (i: number, patch: Partial<Pack>) => setPacks(prev => prev.map((p, j) => i === j ? { ...p, ...patch } : p))
  const read = async () => {
    const receipt = await apiFetch<Receipt>(url + 'dispatch/' + requestId + '/')
    if (receipt.request_id !== requestId || receipt.packages.length !== packs.length ||
        packs.some((p, i) => {
          const saved = receipt.packages[i]
          return saved.reference !== p.reference.trim() || !saved.shipment_no || saved.sources.length !== Object.values(p.portions).filter(Boolean).length ||
            saved.sources.some(s => p.portions[s.line_id] !== s.quantity)
        })) throw new Error('读回的实发明细不一致，请核实出库记录。')
    return receipt
  }
  const submit = useMutation({
    mutationFn: async () => {
      if (locked) return read()
      const payload = {
        request_id: requestId, kind, shipment_date: day, inspector_id: inspector,
        ...(normal ? { order_id: order } : { product_id: product, reason, requested_quantity: requested, customer_code: customer, project_no: project }),
        backfill_reason: backfill,
        checked_history: checked, packages: packs.map(({ reference, portions, ...inspection }) => ({
          reference: reference.trim(), ...(normal ? inspection : {}),
          sources: rows.filter(r => portions[r.line_id]).map(r => ({
            line_id: r.line_id, quantity: portions[r.line_id], expected_used: r.used,
          })),
        })),
      }
      try {
        await apiFetch(url + 'dispatch/', { method: 'POST', body: JSON.stringify(payload) })
      } catch (error) {
        if (typeof error === 'object' && error && 'status' in error && [400, 403, 409].includes(Number(error.status))) throw error
        setLocked(true)
        return read()
      }
      setLocked(true)
      return read()
    },
    retry: false,
    onSuccess: receipt => {
      for (const key of ['inventory', 'quality', 'orders']) void cache.invalidateQueries({ queryKey: [key] })
      done(receipt)
    },
    onSettled: () => { submitting.current = false },
  })
  const frozen = submit.isPending || locked
  return <div className="ob-ledger">
    <Alert type="info" showIcon title="按实际发出的包登记，库存不会再扣一次"
      description={normal ? '按原订单欠交量核对，实发计入交付。' : '只登记已实际发出的货，翔邦临时要货和质量换新不自动抵订单。'} />
    <div className="ob-inputs">
      <label>业务<Select disabled={frozen} aria-label="实发业务" value={kind} onChange={setKind} options={[
        { value: 'REQUEST', label: '翔邦 · 临时要货' }, { value: 'REPLACEMENT', label: '翔邦 · 质量换新' }, { value: 'ORDER', label: '原订单 · 正常补交' },
      ]} /></label>
      <label>实际出货日<DatePicker disabled={frozen} allowClear={false} value={dayjs(day)} disabledDate={d => d.isAfter(dayjs(), 'day')} onChange={d => { if (d) setDay(d.format(formatDay)) }} /></label>
      <label>品检员{normal ? '（必填）' : '（如有）'}<Select aria-label="实发品检员" showSearch allowClear disabled={frozen} optionFilterProp="label"
        value={inspector} onChange={setInspector} placeholder="按实际选择" options={employees.data?.filter(e => e.is_active && ['INSPECTOR','BOTH'].includes(e.role)).map(e => ({ value: e.id, label: e.name + ' ' + e.employee_no }))} /></label>
      {normal ? <label>原订单与项次<Select aria-label="补交订单" disabled={frozen} showSearch optionFilterProp="label" value={order} onChange={setOrder}
        options={orders.data?.filter(match).map(o => ({ value: o.id, label: o.order_no + ' / ' + (o.item_no || '空项次') }))} /></label> : <>
        <label>产品档案<Select aria-label="补货产品档案" disabled={frozen} value={product} placeholder="选择匹配档案" onChange={setProduct}
          options={choices.data?.filter(match).map(p => ({ value: p.id, label: '#' + p.id + ' ' + p.specification + ' / ' + p.material + ' ' + (p.customer_product_no || '') }))} /></label>
        <label>补货原因<Input disabled={frozen} placeholder="填写实际原因" value={reason} maxLength={300} onChange={e => setReason(e.target.value)} /></label>
        <label>客户要求件数（如有）<InputNumber disabled={frozen} min={1} precision={0} value={requested} onChange={n => setRequested(n ?? undefined)} /></label>
        <label>客户代号（如有）<Input disabled={frozen} value={customer} onChange={e => setCustomer(e.target.value)} /></label>
        <label>项目号（如有）<Input disabled={frozen} value={project} onChange={e => setProject(e.target.value)} /></label>
      </>}
      {!recent && <label>往日补录原因<Input disabled={frozen} value={backfill} onChange={e => setBackfill(e.target.value)} /></label>}
    </div>
    {legacy && <Checkbox disabled={frozen} checked={checked} onChange={e => setChecked(e.target.checked)}>已核查旧记录，本次分配的货没有重复登记实发</Checkbox>}
    {rows.map(r => <div className="ob-footer" key={r.line_id}><b>{r.outbound_no} · {r.batch_no} · {r.specification} / {r.material}</b>
      <span>可分 {r.remaining} 件 · 已选 {used(r.line_id)} 件 · 余 {r.remaining - used(r.line_id)} 件</span></div>)}
    {packs.map((p, i) => <article key={i} className="ob-record">
      <div className="ob-footer"><b>第 {i + 1} 包 · {totals(p)} 件</b>
        {packs.length > 1 && <Button type="link" disabled={frozen} onClick={() => setPacks(packs.filter((_, j) => j !== i))}>移除此包</Button>}</div>
      <div className="ob-inputs">
        <label>{normal ? '出货单号' : '本包唯一凭据'}<Input aria-label={'第' + (i + 1) + '包凭据'} disabled={frozen} value={p.reference} maxLength={100} onChange={e => update(i, { reference: e.target.value })} /></label>
        {rows.map(r => <label key={r.line_id}>{r.outbound_no} · {r.container_code}（件）
          <InputNumber aria-label={'第' + (i + 1) + '包 ' + r.outbound_no + ' ' + r.container_code} disabled={frozen}
            min={0} precision={0} value={p.portions[r.line_id] || 0} onChange={n => update(i, { portions: { ...p.portions, [r.line_id]: n ?? 0 } })} /></label>)}
        {normal && (['inspection_quantity', 'qualified_quantity', 'defective_quantity'] as const).map((k, j) =>
          <label key={k}>{['检验件数', '合格件数', '不良件数'][j]}<InputNumber min={0} precision={0} disabled={frozen} value={p[k]} onChange={n => update(i, { [k]: n })} /></label>)}
      </div>
    </article>)}
    <Button block icon={<PlusOutlined />} disabled={frozen || packs.length >= 30} onClick={() => setPacks([...packs, { reference: '',
      portions: Object.fromEntries(rows.map(r => [r.line_id, Math.max(0, r.remaining - used(r.line_id))])) }])}>再拆一包，带入剩余件数</Button>
    {(employees.isError || (normal ? orders.isError : choices.isError)) && <Alert type="error" title="档案或人员查询失败，请返回重查" />}
    {issue() && <div className="ob-muted">{issue()}</div>}
    {submit.isError && <Alert type="error" showIcon title={locked ? '结果待核实，请勿重复提交' : errorText(submit.error)}
      description={locked ? '只重查回执，或返回查询原出库单。' : undefined} />}
    <div className="ob-footer ob-sticky">
      <Button disabled={submit.isPending} onClick={back}>返回出库记录</Button>
      <strong>{packs.length} 包 · 合计 {total} 件</strong>
      <Button type="primary" loading={submit.isPending} disabled={!locked && !!issue()} onClick={() => {
        if (!submitting.current) { submitting.current = true; submit.mutate() }
      }}>{locked ? '只查实发回执' : '确认已发出并登记'}</Button>
    </div>
  </div>
}
