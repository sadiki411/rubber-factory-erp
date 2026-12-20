import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { apiFetch } from '../api/client'
import { DispatchAudit, DispatchReport } from './DispatchReport'
import type { Metric } from './types'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  apiFetch: vi.fn(),
}))

function show(page: 'audit' | 'report', payload: unknown, customer?: Metric['customer'] | 'AC') {
  vi.mocked(apiFetch).mockResolvedValueOnce(payload)
  render(<QueryClientProvider client={new QueryClient()}>
    {page === 'audit' ? <DispatchAudit /> : <DispatchReport customer={customer} />}
  </QueryClientProvider>)
}

it('留痕的工序、去向、状态分别翻译，姓名、任务和时间没有技术编号或原始 ISO 时间', async () => {
  show('audit', { events: [{
    at: '2026-12-17T23:30:01.123456Z', actor: '值班员', action: 'edit',
    source_label: '翔邦 · 退货单 SYN-RET · 订单 A / 项次 2', source_key: 'return:2:2', log_id: 3,
    before: {
      source_key: 'run:1:1', source_label: '生产任务 · 订单 A / 项次 1',
      employee_name: '小甲', employee_id: 3, process: 'WHOLE', stage: 'WHOLE', status: 'DONE',
      started_at: '2026-12-17T23:30:01.123456Z', ended_at: '2026-12-18T12:04:59.987654+08:00',
    },
    after: {
      source_label: '退货单 SYN-RET', employee_name: '小乙', process: 'REWORK', stage: 'DONE',
      status: 'PAUSED', notes: 'WHOLE', pack_count: 3, pieces_per_pack_snapshot: 20, output_pieces: 60,
    },
  }] })
  const summary = await screen.findByText(/12-18 07:30 · 更正 · 值班员/)
  expect(summary).toHaveTextContent('翔邦 · 退货单 SYN-RET · 订单 A / 项次 2')
  fireEvent.click(summary)
  const before = screen.getByText(/^操作前/)
  expect(before).toHaveTextContent('任务 生产任务 · 订单 A / 项次 1')
  expect(before).toHaveTextContent('员工 小甲 · 工序 看整模 · 去向 待看整模 · 状态 已完工')
  expect(before).toHaveTextContent('开始 12-18 07:30 · 结束 12-18 12:04')
  const after = screen.getByText(/^操作后/)
  expect(after).toHaveTextContent('员工 小乙 · 工序 返工 · 去向 已完成 · 状态 已暂停')
  expect(after).toHaveTextContent('备注 WHOLE')
  expect(after).toHaveTextContent('包数 3 · 每包件数 20 · 填报产出件数 60')
  expect(document.body).not.toHaveTextContent(/工序 待看整模|员工编号|return:|run:|#3|2026-|123456|987654/)
})

const metric: Metric = {
  customer: 'A', order_id: null, order_no: '', item_no: '', product_id: 1,
  specification: '规格甲', material: '测试料', employee_id: 2, employee_name: '小甲', employee_no: 'TEST-A',
  seconds: { CHECK: 3600, TRIM: 0, WHOLE: 0, REWORK: 0, MACHINE: 0 }, total_seconds: 3600,
  output: 20, per_hour: 20, note: '', yield_percent: null, combined: false,
}

it('人工报表只为不同人同名时展示工号，同人多规格不重复标注', async () => {
  show('report', { orders: [], manual: [
    metric, { ...metric, product_id: 2, specification: '规格乙' },
    { ...metric, employee_id: 4, employee_name: '同名工', employee_no: 'TEST-B' },
    { ...metric, employee_id: 5, employee_name: '同名工', employee_no: 'TEST-C' },
  ], machine: [] })
  const tab = await screen.findByRole('button', { name: '个人时效' })
  expect(tab.parentElement).toHaveClass('dp-options', 'dp-tabs', 'dp-report-tabs')
  fireEvent.click(tab)
  expect(screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)).toEqual([
    '小甲 · 规格甲 / 测试料', '小甲 · 规格乙 / 测试料',
    '同名工（TEST-B） · 规格甲 / 测试料', '同名工（TEST-C） · 规格甲 / 测试料',
  ])
  expect(document.body).not.toHaveTextContent(/#\d|TEST-A/)
})

it('按客户分别显示翔邦和艾斯霖，整单、整产品和个人的时效各用相应报表', async () => {
  show('report', {
    orders: [metric, { ...metric, customer: 'C', per_hour: 35 }, { ...metric, customer: 'B', per_hour: 12 }],
    products: [{ ...metric, per_hour: 19.25 }], manual: [{ ...metric, customer: 'C', per_hour: 30 }], machine: [],
  })
  await screen.findByText('整单综合时效与良率')
  const group = (name: string) => within(screen.getByRole('region', { name }))
  expect(group('翔邦').getByText('20 件/小时')).toBeVisible()
  expect(group('艾斯霖').getByText('35 件/小时')).toBeVisible()
  expect(screen.queryByText('12 件/小时')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '整产品' }))
  expect(screen.getByText('整产品综合时效')).toBeVisible()
  expect(group('翔邦').getByText('19.25 件/小时')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '个人时效' }))
  expect(screen.getByText('品检员个人时效')).toBeVisible()
  expect(group('艾斯霖').getByText('30 件/小时')).toBeVisible()
})

it('选华橡后只看华橡同规格的时效', async () => {
  const rows = [metric, { ...metric, customer: 'C' }, { ...metric, customer: 'B', per_hour: 99 }]
  show('report', { orders: rows, products: rows, manual: rows, machine: rows }, 'B')
  await screen.findByRole('region', { name: '华橡' })
  for (const name of ['整单良率', '整产品', '个人时效', '品检机']) {
    fireEvent.click(screen.getByRole('button', { name }))
    expect(screen.getByText('99 件/小时')).toBeVisible()
    expect(screen.queryByText('20 件/小时')).toBeNull()
  }
})

it('查同一规格和材质时，整单和个人切换保持筛选，订单号不参与匹配', async () => {
  const rows = [
    { ...metric, specification: 'A11507', material: 'N5501', per_hour: 30 },
    { ...metric, specification: '115', material: 'N5501', per_hour: 25 },
    { ...metric, specification: '999', material: 'N5501', order_no: '115', per_hour: 2 },
  ]
  show('report', { orders: rows, products: rows, manual: rows, machine: [] })
  fireEvent.change(await screen.findByLabelText('规格'), { target: { value: '115' } })
  expect(screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)).toEqual(['115 / N5501', 'A11507 / N5501'])
  fireEvent.change(screen.getByLabelText('点选规格'), { target: { value: 'A11507' } })
  fireEvent.change(screen.getByLabelText('材质'), { target: { value: '5501' } })
  fireEvent.click(screen.getByRole('button', { name: '个人时效' }))
  expect(screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)).toEqual(['小甲 · A11507 / N5501'])
})
