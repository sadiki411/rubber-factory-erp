import { useState } from 'react'
import { Alert, Button, Modal, Select, Space, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { materialReceiptApi, orderApi, toList } from '../api/client'
import type { MaterialReceipt, Order } from '../types'

type Outcome = Awaited<ReturnType<typeof materialReceiptApi.bulkLink>>
const normalized = (value?: string) => (value ?? '').trim().toLowerCase()
function compatible(receipt: MaterialReceipt, order: Order) {
  return [[receipt.order_no, order.order_no], [receipt.item_no, order.item_no],
    [receipt.specification, order.specification], [receipt.material, order.material]]
    .every(([left, right]) => !normalized(left) || !normalized(right) || normalized(left) === normalized(right))
}

export function MaterialReceiptBulkLink({ receipts, onClose, onSaved }: {
  receipts: MaterialReceipt[]; onClose: () => void; onSaved: (outcome: Outcome) => void
}) {
  const [orderId, setOrderId] = useState<number>()
  const [search, setSearch] = useState('')
  const [ids, setIds] = useState<number[]>([])
  const [preview, setPreview] = useState<Outcome>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const orders = useQuery({ queryKey: ['orders', 'bulk-receipt', search], enabled: search.trim().length >= 3,
    queryFn: async ({signal}) => toList(await orderApi.list({q:search.trim(), page_size: 100}, {signal})) })
  const [chosen, setChosen] = useState<Order>()
  const unlinked = receipts.filter(receipt => !receipt.order_id && !receipt.order && (!chosen || compatible(receipt, chosen)))
  const options = [...(chosen ? [chosen] : []), ...(orders.data ?? []).filter(order => order.id !== chosen?.id && order.status !== 'CANCELLED')]
  async function submit(apply: boolean) {
    if (!orderId || !ids.length || busy) return
    setBusy(true); setError('')
    try {
      const result = await materialReceiptApi.bulkLink(ids, orderId, apply, apply ? preview?.preview_token : undefined)
      if (apply) onSaved(result)
      else setPreview(result)
    } catch (e) { setError((e as Error).message); setPreview(undefined) }
    finally { setBusy(false) }
  }
  return <Modal title="批量关联发料到同一订单项次" open footer={null} closable={!busy} onCancel={() => {if (!busy) onClose()}}>
    <Space direction="vertical" style={{width:'100%'}}>
      <Alert type="info" showIcon message="先指定订单项次，可一次勾选最多 250 条匹配的未关联记录。原发料数据和已关联其他订单的记录不会被覆盖。"/>
      {error && <Alert type="error" showIcon message={error}/>}
      <Select style={{width:'100%'}} aria-label="目标订单项次" showSearch filterOption={false} disabled={busy}
        loading={orders.isFetching} placeholder="搜索订单号、规格，再选具体项次" value={orderId} onSearch={setSearch}
        notFoundContent={orders.isError ? '订单查询失败' : '请输入至少 3 个字符'}
        options={options.map(order => ({value: order.id, label: `${order.order_no}/${order.item_no || '无项次'} · ${order.specification}/${order.material || '-'}`}))}
        onChange={id => {setOrderId(id); setChosen(options.find(order => order.id === id)); setIds([]); setPreview(undefined)}} />
      <Select mode="multiple" style={{width:'100%'}} aria-label="待关联发料记录" showSearch optionFilterProp="label" maxTagCount={4}
        disabled={!chosen || busy} value={ids} placeholder="勾选发料记录（使用发料列表当前筛选）"
        options={unlinked.map(row => ({value:row.id, label:`#${row.id} · ${row.batch_no || '无批号'} · ${row.specification} ${row.material} · ${row.weight_kg} kg`}))}
        onChange={values => {setIds(values.slice(0,250)); setPreview(undefined)}} />
      <Button disabled={!chosen || !unlinked.length || unlinked.length > 250 || busy} onClick={() => {setIds(unlinked.map(row => row.id)); setPreview(undefined)}}>选中当前符合条件的 {unlinked.length} 条</Button>
      {unlinked.length > 250 && <Typography.Text type="secondary">记录超过 250 条，请退出后缩小发料筛选，或分批勾选。</Typography.Text>}
      {preview && <Alert type="info" message={`${preview.order_no}/${preview.item_no || '-'} · 新关联 ${preview.count} 条 · ${preview.weight_kg} kg`}/>}
      <Space wrap>
        <Button disabled={!orderId || !ids.length} loading={busy} onClick={() => void submit(false)}>核对所选 {ids.length} 条</Button>
        <Button type="primary" disabled={!preview?.count} loading={busy} onClick={() => void submit(true)}>确认批量关联</Button>
      </Space>
    </Space>
  </Modal>
}
