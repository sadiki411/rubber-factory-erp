import { useState } from 'react'
import { Alert, Button, Form, Input, Modal, Space, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { apiFetch } from '../api/client'

const url = '/api/inventory/return-receipts/'
type InputValues = { numbers: string; customer_only: string; received_on: string }
type Body = Omit<InputValues, 'numbers'> & { case_ids: number[] }
type Preview = { location: string; total: number; token: string; rows: {
  id: number; return_no: string; shipment_no: string; unit_no: number; card_no: string;
  specification: string; material: string; quantity: number; received: boolean; date:string
  allocations?: {order_id?:number; order_no?:string; item_no?:string; quantity:number}[]
}[] }

function parseReturnIds(text: string) {
  const result = new Set<number>()
  for (const part of text.trim().split(/[\s,，、;；]+/)) {
    const match = /^R?([1-9]\d{0,8})(?:[-–]R?([1-9]\d{0,8}))?$/i.exec(part)
    if (!match) throw Error('请填写退货编号，例如 R10、R12 或 R20-R25。')
    const from = Number(match[1]), to = Number(match[2] ?? match[1])
    if (to < from || to - from >= 150) throw Error('退货编号范围无效；一次最多 150 批。')
    for (let id = from; id <= to; id++) result.add(id)
    if (result.size > 150) throw Error('一次最多 150 批。')
  }
  return [...result]
}

export function InventoryReturnReceipt({ enabled, onSaved }: { enabled: boolean; onSaved: () => void }) {
  const access = useQuery({ queryKey: ['inventory', 'return-receipt-access'], enabled, retry: false,
    queryFn: () => apiFetch<{can_receive: boolean}>(url) })
  const [open, setOpen] = useState(false)
  const [form] = Form.useForm<InputValues>()
  const [pending, setPending] = useState<{body: Body; preview: Preview}>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  if (!enabled || !access.data?.can_receive) return null
  async function preview({numbers, ...rest}: InputValues) {
    setBusy(true); setError(''); setPending(undefined)
    try {
      const body = {...rest, case_ids: parseReturnIds(numbers)}
      const preview = await apiFetch<Preview>(url, {method: 'POST', body: JSON.stringify(body)})
      setPending({preview, body})
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  async function confirm() {
    if (!pending || busy || pending.preview.rows.some(row => row.received)) return
    setBusy(true); setError('')
    try {
      const result = await apiFetch<Preview>(url, {method: 'POST', body: JSON.stringify({...pending.body, token: pending.preview.token})})
      setMessage(`已入库 ${result.rows.length} 批、${result.total.toLocaleString()} 件；订单交付未变更。`)
      setOpen(false); setPending(undefined); form.resetFields(); onSaved()
    } catch (err) { setError((err as Error).message); setPending(undefined) }
    finally { setBusy(false) }
  }
  return <>
    <Button onClick={() => {setOpen(true); setMessage(''); setError('')}}>K10 退货分批入库</Button>
    {message && <Typography.Text type="success" role="status">{message}</Typography.Text>}
    <Modal title="K10 · 客户实退分批入库" open={open} footer={null} closable={!busy}
      onCancel={() => {if (!busy) {setOpen(false); setPending(undefined)}}}>
      <Space direction="vertical" style={{width:'100%'}}>
        <Alert type="info" showIcon message="只登记已实际放入铁框的退货。每包独立，保留原退货单和包号，不更改订单或增加退货。"/>
        {error && <Alert type="error" showIcon message={error}/>}
        <Form form={form} layout="vertical" onFinish={preview} disabled={busy}
          initialValues={{received_on: dayjs().format('YYYY-MM-DD')}} onValuesChange={() => setPending(undefined)}>
          <Form.Item name="numbers" label="退货记录编号" rules={[{ required: true }]}><Input.TextArea placeholder="R10、R12 或 R20-R25" maxLength={1600}/></Form.Item>
          <Form.Item name="received_on" label="实际入库日期" rules={[{required: true}]}><Input type="date" max={dayjs().format('YYYY-MM-DD')}/></Form.Item>
          <Form.Item name="customer_only" label="仅供客户（提醒）" rules={[{required: true, whitespace:true}]}><Input maxLength={150}/></Form.Item>
          <Button htmlType="submit" loading={busy}>预览退货批次</Button>
        </Form>
        {pending && <>
          <Alert type={pending.preview.rows.some(row => row.received) ? 'warning' : 'info'} showIcon
            message={`${pending.preview.rows.length} 个实体包 · ${pending.preview.total.toLocaleString()} 件 · 不合格，仅供 ${pending.body.customer_only}`}/>
          <div style={{ maxHeight: 250, overflow: 'auto' }}>{pending.preview.rows.map(row =>
            <div key={row.id}>{row.return_no} · {row.date} · {row.shipment_no}/{row.unit_no} · {row.card_no || '未关联卡'} · {row.specification}/{row.material} · {row.quantity.toLocaleString()} 件{row.received ? '（已入库）' : ''}
              {!!row.allocations?.length && <div>{row.allocations.map(a=>`${a.order_no? a.order_no+'/'+(a.item_no||'—') : '项次未明确'}：${a.quantity.toLocaleString()} 件`).join('；')}</div>}
            </div>
          )}</div>
          <Button type="primary" disabled={pending.preview.rows.some(row => row.received)} loading={busy} onClick={() => void confirm()}>确认这批实物入库</Button>
        </>}
      </Space>
    </Modal>
  </>
}
