import { EyeInvisibleOutlined, EyeOutlined } from '@ant-design/icons'
import { Button, Input, Select, Table, Tag, Typography, type TableColumnsType } from 'antd'
import { useState } from 'react'
import type { PriceRow, SupplyType } from '../api/settlementPrices'

const statusLabels = {
  NEW: ['新价', 'green'], CHANGED: ['变价', 'orange'], DUPLICATE: ['重复', 'default'],
  CONFLICT: ['隔离', 'red'], SAVED: ['已保存', 'blue'],
}
const supplies = { UNKNOWN: '待核', NORMAL: '正常', SUPPLEMENT: '补料' }

function importTime(value: string) {
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short', hour12: false,
  })
}

export function MonthlyCounts({ rows }: { rows: PriceRow[] }) {
  const months = new Map<string, { lines: number, eligible: number, saved: number, duplicate: number, conflict: number }>()
  for (const row of rows) {
    const count = months.get(row.month) ?? { lines: 0, eligible: 0, saved: 0, duplicate: 0, conflict: 0 }
    count.lines += row.source_rows.length
    if (row.status === 'SAVED') count.saved++
    else if (row.status === 'DUPLICATE') count.duplicate++
    else if (row.status === 'CONFLICT') count.conflict++
    else count.eligible++
    months.set(row.month, count)
  }
  return <div className="price-months">
    {[...months.entries()].sort().map(([month, count]) => (
      <div key={month}>
        <b>{month}</b> · 原表 {count.lines} 行 · {count.saved ? `已保存 ${count.saved}` : `可写 ${count.eligible}`} 条
        · 重复 {count.duplicate} 条 · 隔离 {count.conflict} 条
      </div>
    ))}
  </div>
}

export function SupplySelector({ value, onChange, disabled }: {
  value?: SupplyType, onChange: (value?: SupplyType) => void, disabled?: boolean,
}) {
  return <Select aria-label="筛选供料性质" placeholder="全部供料" allowClear value={value} onChange={onChange}
    disabled={disabled} options={Object.entries(supplies).map(([value, label]) => ({ value, label }))} />
}

export function SettlementPriceTable({ rows, history = false }: { rows: PriceRow[], history?: boolean }) {
  const [show, setShow] = useState(false)
  const [search, setSearch] = useState('')
  const [supply, setSupply] = useState<SupplyType>()
  const [status, setStatus] = useState<PriceRow['status']>()
  const needle = search.trim().toUpperCase()
  const filtered = rows.filter(row =>
    (!supply || row.supply_type === supply) && (!status || row.status === status) &&
    (!needle || [row.month, row.code, row.project, row.spec, row.material, row.customer, row.product_id, row.batch_id]
      .some(value => value != null && String(value).toUpperCase().includes(needle))),
  )
  const columns: TableColumnsType<PriceRow> = [
    { title: '账月 / 客户', key: 'month', width: 112, render: (_, row) => <>
      <b>{row.month}</b><br />{row.customer} · {supplies[row.supply_type]}
    </> },
    { title: '结算编号 / 项目号', key: 'code', width: 170, render: (_, row) => <>
      {row.code}<br /><Typography.Text type="secondary">{row.project}</Typography.Text>
    </> },
    { title: '档案 / 规格 / 材质', key: 'product', width: 165, render: (_, row) => <>
      {row.product_id ? <strong>#{row.product_id} </strong> : null}{row.spec}<br />{row.material}
    </> },
    { title: '税前元/件', key: 'price', width: 150, hidden: !show, render: (_, row) => <>
      <b>{row.price ?? '待核'}</b>
      {row.previous_month && row.previous_price && <div>对照 {row.previous_month}<br />{row.previous_price}</div>}
    </> },
    { title: '客户列账件数', dataIndex: 'quantity', width: 116, align: 'right',
      render: (value: number) => value.toLocaleString('zh-CN') },
    { title: history ? '来源 / 导入时间' : '状态 / 核对依据', key: 'status', render: (_, row) => <>
      {!history && <Tag color={statusLabels[row.status][1]}>{statusLabels[row.status][0]}</Tag>}
      {row.reason}
      {row.batch_id && <div>批次 #{row.batch_id} {row.imported_at && importTime(row.imported_at)}
        {show && row.imported_by && <div>导入人 {row.imported_by}</div>}
      </div>}
      <details>
        <summary>入库明细 {row.source_rows.length} 行 · 订单依据 {row.order_ids.length} 项</summary>
        原表行号 {row.source_rows.join('、')}
        {row.order_ids.length > 0 && <div>档案核对用订单 ID {row.order_ids.join('、')}</div>}
      </details>
    </> },
  ]

  return <>
    <div className="price-tools">
      <Input allowClear aria-label="筛选参考价" placeholder="账月、编号、项目号、规格、材质或批次"
        value={search} onChange={event => setSearch(event.target.value)} />
      <SupplySelector value={supply} onChange={setSupply} />
      {!history && <Select aria-label="筛选预览状态" placeholder="全部状态" allowClear value={status} onChange={setStatus}
        options={[...new Set(rows.map(row => row.status))].map(value => ({ value, label: statusLabels[value][0] }))} />}
      <Button icon={show ? <EyeInvisibleOutlined /> : <EyeOutlined />} onClick={() => setShow(!show)}>
        {show ? '隐藏单价和导入人' : '显示单价和导入人'}
      </Button>
    </div>
    <Table size="small" dataSource={filtered} columns={columns} scroll={{ x: show ? 990 : 840 }}
      rowKey={row => [row.customer, row.code, row.month, row.supply_type, row.batch_id].join('/')}
      locale={{ emptyText: rows.length ? '没有符合筛选条件的参考价' : '暂无结算参考价' }}
      pagination={{ defaultPageSize: 10, size: 'small', showSizeChanger: false, showTotal: n => `共 ${n} 条` }} />
  </>
}
