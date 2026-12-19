import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ApiError, apiFetch } from '../api/client'
import DispatchPage from './DispatchPage'
import type { Board, Command, Source, WorkLog } from './types'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  apiFetch: vi.fn(),
}))
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

const finished: Source = {
  key: 'run:7:8', group: 'DONE', queue: true, stage: 'WHOLE', version: 0,
  customer: 'A', product_id: 6, run_id: 7, order_id: 8, return_id: null, piece_return_id: null,
  order_no: 'SYNTH-01', item_no: '2', return_no: '', specification: '产品甲', material: '测试料',
  photo: '/media/demo.png', whole_mold: 'REQUIRED', mode: 'MACHINE', completed_at: '2026-12-18T01:54:00Z',
  molds: 50, pieces: 1000,
}
const returned: Source = {
  ...finished, key: 'return:3:8', group: 'RETURN', run_id: null, return_id: 3, return_no: 'RET-TEST',
  stage: 'MANUAL', specification: '退回甲', molds: null,
}
const product: Source = {
  ...returned, key: 'product:6:A', group: 'PRODUCT', order_id: null, return_id: null, return_no: '',
  order_no: '', item_no: '', queue: false, specification: '选临时产品',
}
const timer: WorkLog = {
  id: 10, version: 3, source: finished, status: 'ACTIVE', process: 'WHOLE', temporary: false,
  employee_id: 1, employee_name: '甲工', started_at: '2026-12-18T02:30:00Z', ended_at: null,
  notes: '', effective_seconds: 0, auto_paused: false, overtime: false,
}
let board: Board
const calls: (Command & { request_id: string })[] = []
let update: (cmd: Command) => void
const api = vi.mocked(apiFetch)
const click = (text: string | RegExp) => fireEvent.click(screen.getByRole('button', { name: text }))
async function renderBoard(manager = false, readOnly = false) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <DispatchPage manager={manager} readOnly={readOnly} />
  </QueryClientProvider>)
  await screen.findByText('已下机待安排')
}
const close = () => waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

beforeEach(() => {
  board = {
    now: '2026-12-18T11:30:00+08:00', logs: [], sources: [finished, returned, product],
    employees: [{ id: 1, name: '甲工' }, { id: 2, name: '乙工' }],
  }
  calls.length = 0
  update = () => {}
  api.mockReset().mockImplementation(async (path, init) => {
    if (path !== '/api/dispatch/') throw new ApiError(403, '无权限')
    if (!init?.body) return structuredClone(board)
    const cmd = JSON.parse(String(init.body))
    calls.push(cmd)
    update(cmd)
    const src = board.sources.find(s => s.key === cmd.source_key) || board.sources[0]
    return { log_id: timer.id, stage: src.stage, source_key: src.key }
  })
})

it('看整模完工自动选分流，机检只在负责人队列显示，也能直接改回人工', async () => {
  update = cmd => {
    if (cmd.action === 'start') board.logs = [timer]
    if (cmd.action === 'finish') {
      board.logs = [{ ...timer, status: 'DONE' }]
      board.sources[0] = { ...finished, stage: 'CHOOSE', version: 1 }
    }
    if (cmd.action === 'route' && cmd.stage !== 'RESET') board.sources[0] = { ...finished, stage: cmd.stage, version: 2 }
  }
  await renderBoard(true)
  expect(screen.getByText('下机 12-18 09:54')).toBeVisible()
  expect(screen.getByRole('img', { name: '产品甲 产品照片' })).toHaveAttribute('src', '/media/demo.png')
  click(/甲工/)
  click(/安排看整模/)
  click(/开始看整模/)
  await close()
  expect(calls[0]).toMatchObject({ action: 'start', process: 'WHOLE', employee_id: 1, source_key: finished.key })
  click(/完工/)
  await screen.findByRole('dialog')
  expect(screen.getByRole('button', { name: /转品检机/ })).toHaveClass('dp-primary')
  click(/转品检机/)
  await close()
  expect(screen.queryByText('产品甲')).toBeNull()
  click('品检机')
  expect(screen.getByText('产品甲')).toBeVisible()
  click(/改回人工检/)
  await waitFor(() => expect(screen.queryByText('产品甲')).toBeNull())
  click('现场派工')
  expect(screen.getByText('产品甲')).toBeVisible()
  expect(calls[3]).toMatchObject({ action: 'route', stage: 'MANUAL', version: 2 })
})

it('平板隐藏管理报表和机检计时，只有翔邦退货可跳过，支持恢复', async () => {
  board.sources.push({ ...returned, key: 'piece:4:8', customer: 'C', specification: '退回乙' })
  board.logs = [{ ...timer, process: 'MACHINE', employee_name: '机检操作人' }]
  update = cmd => {
    if (cmd.action === 'route') board.sources[1] = { ...returned, stage: cmd.stage === 'SKIP' ? 'SKIP' : 'MANUAL', version: 2 }
  }
  await renderBoard()
  expect(screen.queryByRole('button', { name: /时效|留痕|品检机/ })).toBeNull()
  expect(screen.queryByText(/机检操作人/)).toBeNull()
  click(/免返工跳过/)
  await waitFor(() => expect(screen.queryByText('退回甲')).toBeNull())
  click('去向与恢复')
  click(/恢复待安排/)
  await waitFor(() => expect(screen.queryByText('退回甲')).toBeNull())
  expect(calls[0]).toMatchObject({ action: 'route', source_key: returned.key, stage: 'SKIP' })
  expect(calls[1]).toMatchObject({ action: 'route', source_key: returned.key, stage: 'RESET' })
  expect(api.mock.calls.every(c => c[0] === '/api/dispatch/')).toBe(true)
})

it('临时返工按产品开始，网络丢回复后只按原请求重试，误点需确认撤回', async () => {
  board.logs = [timer]
  update = cmd => {
    if (cmd.action === 'start') {
      if (calls.length === 1) throw new TypeError('network')
      board.logs = [{ ...timer, process: 'REWORK', temporary: true, source: product }]
    } else if (cmd.action === 'void') board.logs = []
  }
  await renderBoard()
  click(/甲工/)
  click(/临时返工/)
  click(/选临时产品/)
  expect(screen.getByText(/自动结束上一项/)).toBeInTheDocument()
  click(/开始返工/)
  await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: /开始返工/ })).toBeDisabled()
  click('用原请求重试')
  await close()
  expect(calls[0]).toMatchObject({ action: 'start', source_key: product.key, temporary: true, employee_id: 1, process: 'REWORK' })
  expect(calls[1]).toEqual(calls[0])
  expect(calls[0].request_id).toBeTruthy()
  click(/点错了/)
  click('返回')
  expect(calls).toHaveLength(2)
  click(/点错了/)
  click('确认撤回')
  await close()
  expect(calls[2]).toMatchObject({ action: 'void', log_id: 10, version: 3 })
  expect(screen.queryByText('选临时产品')).toBeNull()
})

it('事后可改人、补关联退货、延长加班，保留未改时间精度', async () => {
  board.logs = [{ ...timer, process: 'REWORK', source: product, status: 'PAUSED', temporary: true,
    started_at: '2026-12-18T02:30:15.123456Z', ended_at: '2026-12-18T10:00:00Z' }]
  await renderBoard()
  click('最近记录')
  click('更正 / 关联退货单')
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.change(dialog.getByLabelText('作业人'), { target: { value: '2' } })
  fireEvent.change(dialog.getByLabelText(/产品、订单/), { target: { value: returned.key } })
  fireEvent.change(dialog.getByLabelText(/实际结束时间（北京）/), { target: { value: '2026-12-18T20:15' } })
  fireEvent.click(dialog.getByRole('checkbox'))
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '补登' } })
  click('保存更正')
  await close()
  expect(calls[0]).toMatchObject({ action: 'edit', log_id: 10, employee_id: 2, overtime: true,
    source_key: returned.key, notes: '补登', started_at: '2026-12-18T02:30:15.123456Z', ended_at: '2026-12-18T20:15:00+08:00' })
})

it('同名员工显示工号，拒绝访问后不显示过期管理数据', async () => {
  board.employees = [1, 2].map(id => ({ id, name: '测试工', employee_no: 'DEMO' + id }))
  await renderBoard(true)
  expect(screen.getByText(/DEMO2/)).toBeVisible()
  click('时效与良率')
  expect(await screen.findByText('没有查看权限')).toBeVisible()
})

it('只读平板不能派工或改记录', async () => {
  board.logs = [timer]
  await renderBoard(false, true)
  expect(screen.queryByRole('button', { name: /安排|撤回|暂停|完工|跳过|分流|临时/ })).toBeNull()
  click('最近记录')
  expect(screen.queryByRole('button', { name: /撤回|更正/ })).toBeNull()
  expect(calls).toHaveLength(0)
})

it('负责人机检单独开始、暂停和换规格，按当前来源提交', async () => {
  board.sources = [
    { ...finished, stage: 'MACHINE', version: 2 },
    { ...finished, stage: 'MACHINE', key: 'run:9:8', specification: '产品乙', version: 5 },
  ]
  update = cmd => {
    if (cmd.action === 'start') board.logs = [{ ...timer, source: board.sources.find(s => s.key === cmd.source_key)!, employee_id: null, process: 'MACHINE' }]
    if (cmd.action === 'pause') board.logs = [{ ...board.logs[0], status: 'PAUSED', machine_pending: true }]
    if (cmd.action === 'resume') board.logs = [
      { ...board.logs[0], machine_pending: false },
      { ...board.logs[0], id: 11, status: 'ACTIVE', machine_pending: false },
    ]
  }
  await renderBoard(true)
  click('品检机')
  click(/产品甲.*安排机检/)
  click(/开始机检/)
  await close()
  expect(calls[0]).toMatchObject({ process: 'MACHINE', employee_id: null, version: 2, source_key: finished.key })
  expect(screen.queryByRole('button', { name: /产品甲.*安排机检/ })).toBeNull()
  click(/产品乙.*安排机检/)
  expect(within(screen.getByRole('dialog')).getByText(/自动结束上一项.*产品甲/)).toBeInTheDocument()
  click(/开始机检/)
  await close()
  expect(calls[1]).toMatchObject({ process: 'MACHINE', version: 5, source_key: 'run:9:8' })
  click(/暂停/)
  await screen.findByText('已暂停的机检任务')
  expect(calls[2]).toMatchObject({ action: 'pause', log_id: 10, version: 3 })
  expect(screen.queryByRole('button', { name: /产品乙.*安排机检/ })).toBeNull()
  click(/继续/)
  await screen.findByText('正在机检')
  expect(calls[3]).toMatchObject({ action: 'resume', log_id: 10, version: 3 })
  expect(screen.queryByText('已暂停的机检任务')).toBeNull()
  expect(screen.queryByRole('button', { name: /产品乙.*安排机检/ })).toBeNull()
})

it('整单团队产出未登记不显示假零，有明确零值时保留且不算时效', async () => {
  await renderBoard(true)
  const row = {
    customer: 'C', order_no: 'DEMO', item_no: '1', specification: '产品甲', material: '测试料',
    seconds: { WHOLE: 0, CHECK: 1200, TRIM: 0, REWORK: 0, MACHINE: 0 },
    total_seconds: 1200, output: null, per_hour: null, note: '无产出', combined: true, yield_percent: null,
  }
  api.mockResolvedValueOnce({ orders: [row, { ...row, item_no: '2', output: 0, note: '已实退' }], manual: [], machine: [] })
  click('时效与良率')
  const missing = (await screen.findByText('无产出')).closest('article')!
  expect(screen.getByText(/历史工时未补齐时仅供参考/)).toBeVisible()
  expect(within(missing).getAllByText('未登记')).toHaveLength(2)
  expect(within(missing).getByText('合并组良率')).toBeVisible()
  expect(within(missing).queryByText('0 件')).toBeNull()
  const zero = screen.getByText('已实退').closest('article')!
  expect(within(zero).getByText('0 件')).toBeVisible()
  expect(within(zero).getByText('未登记')).toBeVisible()
})

it('原单已结时不恢复待安排，失效来源需明确改关联后才能继续', async () => {
  const closed: Source = { ...finished, queue: false, stage: 'DONE', version: 2 }
  board.sources = [closed, returned]
  board.logs = [
    { ...timer, source: { ...closed, archived: true }, status: 'PAUSED', ended_at: '2026-12-18T03:00:00Z' },
    { ...timer, id: 11, source: closed, status: 'DONE' },
  ]
  await renderBoard()
  click('去向与恢复')
  expect(screen.queryByRole('button', { name: /恢复待安排/ })).toBeNull()
  click('最近记录')
  expect(screen.getByText('原来源已停用，请更正关联')).toBeVisible()
  expect(screen.queryByRole('button', { name: /继续/ })).toBeNull()
  expect(screen.getByRole('button', { name: /重新打开/ })).toBeVisible()
  click('更正关联')
  expect(screen.getByRole('button', { name: '保存更正' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText(/产品、订单或退货单/), { target: { value: returned.key } })
  click('保存更正')
  await close()
  expect(calls[0]).toMatchObject({ action: 'edit', source_key: returned.key })
})

it('仅列出仍可继续的最新机检暂停段，可直接完工，同规格其他来源保留待检', async () => {
  const source: Source = { ...finished, stage: 'MACHINE', version: 4 }
  const paused: WorkLog = { ...timer, process: 'MACHINE', status: 'PAUSED', employee_id: null, source, machine_pending: true }
  board.sources = [source, { ...source, run_id: 9, key: 'run:9:8' }]
  board.logs = [
    paused,
    { ...paused, id: 11, machine_pending: false },
    { ...paused, id: 12, source: { ...source, stage: 'MANUAL' } },
    { ...paused, id: 13, status: 'VOID' },
    { ...paused, id: 14, status: 'DONE' },
    { ...paused, id: 15, source: { ...source, archived: true } },
  ]
  update = cmd => {
    if (cmd.action === 'finish') {
      board.logs = [{ ...paused, status: 'DONE', machine_pending: false }]
      board.sources[0] = { ...source, stage: 'DONE' }
    }
  }
  await renderBoard(true)
  click('品检机')
  expect(screen.getAllByRole('button', { name: /继续/ })).toHaveLength(1)
  expect(screen.getAllByRole('button', { name: /安排机检/ })).toHaveLength(1)
  expect(screen.getByRole('button', { name: /任务 #9.*安排机检/ })).toBeVisible()
  click(/完工/)
  await waitFor(() => expect(screen.queryByText('已暂停的机检任务')).toBeNull())
  expect(calls[0]).toMatchObject({ action: 'finish', log_id: 10, version: 3 })
})
