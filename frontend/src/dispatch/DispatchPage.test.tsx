import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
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
    return { log_id: timer.id, log_ids: cmd.employee_ids?.map((_: number, i: number) => timer.id + i), stage: src.stage, source_key: src.key }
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
  expect(screen.getByRole('button', { name: /产品甲.*安排机检/ })).toBeVisible()
  click(/改回人工检/)
  await waitFor(() => expect(screen.queryByText('产品甲')).toBeNull())
  click('现场派工')
  expect(screen.getByRole('button', { name: /产品甲.*安排人工检/ })).toBeVisible()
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

const exitRetry = '刷新核对 / 退出重试'
async function interruptStart() {
  await renderBoard()
  click(/甲工/)
  click(/安排看整模/)
  api.mockRejectedValueOnce(new TypeError('Failed to fetch'))
  click(/开始看整模/)
  await screen.findByText('无法连接服务器，请检查网络')
}

it('主屏暂停丢失响应时把包含两个出口的告警滚到视野内', async () => {
  board.logs = [timer]
  await renderBoard()
  click(/甲工/)
  const original = HTMLElement.prototype.scrollIntoView
  const scroll = vi.fn()
  HTMLElement.prototype.scrollIntoView = scroll
  try {
    api.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    click(/暂停/)
    const alert = await screen.findByRole('alert')
    expect(scroll.mock.contexts).toContain(alert)
    expect(within(alert).getByRole('button', { name: exitRetry })).toBeEnabled()
    expect(within(alert).getByRole('button', { name: '用原请求重试' })).toBeEnabled()
  } finally {
    HTMLElement.prototype.scrollIntoView = original
  }
})

it('重试逐次给出进度和超时、网关错误，两个出口互斥且只发送原请求', async () => {
  await interruptStart()
  const fail = (count: number, error: Error) => {
    let reject!: (reason: Error) => void
    api.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail }))
    click('用原请求重试')
    const retry = screen.getByRole('button', { name: `重试中…（第 ${count} 次）` })
    expect(retry).toBeDisabled()
    expect(screen.getByRole('button', { name: exitRetry })).toBeDisabled()
    fireEvent.click(retry)
    reject(error)
  }
  fail(1, new DOMException('Aborted', 'AbortError'))
  await screen.findByText('请求超时(20秒)')
  fail(2, new ApiError(502, 'Bad Gateway'))
  expect(await screen.findByText('服务器繁忙(502)')).toBeVisible()
  expect(api.mock.calls).toHaveLength(4)
  for (const [, init] of api.mock.calls.slice(1)) {
    expect(init).toMatchObject({ method: 'POST', body: api.mock.calls[1][1]?.body, cache: 'no-store' })
  }
})

it('离线核对也会尝试 GET，失败留锁，读到新状态才退出且不重复开工', async () => {
  await interruptStart()
  onlineManager.setOnline(false)
  try {
    api.mockRejectedValueOnce(new ApiError(503, 'Unavailable'))
    click(exitRetry)
    await screen.findByText('服务器繁忙(503)')
    expect(screen.getByRole('button', { name: /开始看整模/ })).toBeDisabled()
    board.logs = [timer]
    click(exitRetry)
    await close()
    expect(await screen.findByText('已刷新最新状态，请核对刚才是否已派工，如未派上请重新操作')).toBeVisible()
    expect(screen.getByRole('button', { name: /完工/ })).toBeEnabled()
    expect(api.mock.calls.filter(([, init]) => init?.body)).toHaveLength(1)
    expect(api.mock.calls.slice(2).map(([path, init]) => [path, init?.cache, init?.body])).toEqual([
      ['/api/dispatch/', 'no-store', undefined], ['/api/dispatch/', 'no-store', undefined],
    ])
  } finally {
    onlineManager.setOnline(true)
  }
})

it.each([401, 403])('核对被拒 %i 提示登录并隐藏过期数据，旧查询错误不吞掉原请求重试', async status => {
  await interruptStart()
  api.mockRejectedValueOnce(new ApiError(status, 'Forbidden'))
  click(exitRetry)
  await screen.findByText(/请重新登录/)
  expect(screen.queryByText('产品甲')).toBeNull()
  api.mockRejectedValueOnce(new ApiError(status, 'Forbidden'))
  click('用原请求重试')
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('请重新登录'))
  expect(api.mock.calls[3][1]?.body).toBe(api.mock.calls[1][1]?.body)
  click('用原请求重试')
  await screen.findByText('已下机待安排')
  expect(calls[0]).toEqual(JSON.parse(String(api.mock.calls[1][1]?.body)))
  expect(screen.queryByText(/网络中断/)).toBeNull()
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

it.each(['resume', 'start'])('人工暂停后通过 %s 续接，清除主屏提醒，旧段只保留更正和撤回', async action => {
  const source: Source = { ...finished, stage: 'MANUAL', specification: '79.5X3', customer: 'C', pieces_per_pack: 25 }
  const first: WorkLog = { ...timer, id: 9, process: 'CHECK', source }
  board.sources = [source]
  board.logs = [first]
  update = cmd => {
    if (cmd.action === 'pause') {
      board.logs = [{ ...first, status: 'PAUSED', pause_pending: true, ended_at: '2026-12-18T03:00:00Z', effective_seconds: 1800 }]
    } else if (cmd.action === action) {
      board.logs = [
        { ...first, id: timer.id, started_at: '2026-12-18T03:15:00Z' },
        { ...board.logs[0], pause_pending: false, pause_superseded: true },
      ]
    }
  }
  await renderBoard()
  click(/甲工/)
  click(/暂停/)
  await screen.findByText('已暂停待续接')
  expect(screen.getByRole('button', { name: /甲工.*暂停 1 项/ })).toBeVisible()
  if (action === 'resume') {
    click(/继续/)
    expect(calls[1]).toMatchObject({ action: 'resume', log_id: first.id, version: first.version })
  } else {
    click(/79.5X3.*安排人工检/)
    const dialog = within(screen.getByRole('dialog'))
    fireEvent.click(dialog.getByRole('button', { name: /甲工.*暂停 1 项/ }))
    click(/开始初检/)
    await close()
    expect(calls[1]).toMatchObject({ action: 'start', employee_id: 1, source_key: source.key, process: 'CHECK' })
  }
  await screen.findByText(/进行中/)
  expect(screen.queryByText('已暂停待续接')).toBeNull()
  expect(screen.queryByText('暂停 1 项')).toBeNull()
  click('最近记录')
  const [current, old] = screen.getAllByRole('article')
  expect(current).toHaveTextContent('进行中')
  expect(old).toHaveTextContent('暂停段 · 已续接')
  expect(old).toHaveTextContent('30 分')
  expect(old).not.toHaveTextContent('已暂停')
  expect(within(old).queryByRole('textbox')).toBeNull()
  expect(within(old).getAllByRole('button')).toHaveLength(2)
  expect(within(old).getByRole('button', { name: '更正 / 加班' })).toBeEnabled()
  expect(within(old).getByRole('button', { name: /点错了·撤回/ })).toBeEnabled()
})

it('人工暂停按客户筛选，切规格仍可完工，精确排除进行中的同人同来源同工序', async () => {
  const paused: WorkLog = { ...timer, status: 'PAUSED', pause_pending: true }
  board.logs = [
    { ...timer, id: 11 }, paused,
    { ...paused, id: 12, employee_id: 2 },
    { ...paused, id: 13, process: 'TRIM' },
    { ...paused, id: 14, source: { ...finished, key: 'run:9:8', run_id: 9 } },
    { ...paused, id: 15, source: { ...finished, customer: 'C', key: 'order:4' }, auto_paused: true },
    { ...paused, id: 16, process: 'MACHINE', employee_id: null },
    { ...paused, id: 17, temporary: true },
  ]
  update = cmd => {
    if (cmd.action === 'finish') board.logs = board.logs.map(r => r.id === cmd.log_id
      ? { ...r, status: 'DONE', pause_pending: false } : r)
  }
  await renderBoard(true)
  click('翔邦')
  expect(screen.getByRole('button', { name: /甲工.*看整模.*暂停 2 项/ })).toBeVisible()
  expect(screen.getByRole('button', { name: /乙工.*暂停 1 项/ })).toBeVisible()
  expect(screen.getAllByRole('button', { name: /继续/ })).toHaveLength(3)
  click('艾斯霖')
  fireEvent.change(screen.getByLabelText('规格'), { target: { value: '另一规格' } })
  expect(screen.getByText(/下班已暂停/)).toBeVisible()
  click(/完工/)
  await waitFor(() => expect(screen.queryByText('已暂停待续接')).toBeNull())
  expect(calls[0]).toMatchObject({ action: 'finish', log_id: 15, version: 3 })
})

it('搜索连续输入不丢焦点，规格和材质只匹配本列，全队列按精确、前缀、包含排序，点选只留该值', async () => {
  board.sources = [
    { ...finished, key: '1', specification: 'A11507', material: 'N5501' },
    { ...finished, key: '2', specification: '11507', material: 'N5502' },
    { ...finished, key: '3', specification: '115', group: 'LIVE', material: 'N5501' },
    { ...finished, key: '4', specification: 'N5501', material: '115', order_no: '115' },
    { ...finished, key: '5', specification: 'B115', customer: 'B' },
  ]
  await renderBoard()
  const cards = () => screen.getAllByRole('article').map(node => node.querySelector('strong')!.textContent)
  const input = screen.getByLabelText('规格')
  input.focus()
  for (const value of ['1', '11', '115']) {
    fireEvent.change(input, { target: { value } })
    expect(input).toHaveFocus()
  }
  expect(cards()).toEqual(['115', '11507', 'A11507'])
  fireEvent.change(screen.getByLabelText('材质'), { target: { value: 'n5501' } })
  expect(cards()).toEqual(['115', 'A11507'])
  const options = screen.getByLabelText('点选规格')
  expect(within(options).queryByRole('option', { name: 'B115' })).toBeNull()
  fireEvent.change(options, { target: { value: '115' } })
  expect(cards()).toEqual(['115'])
  click('清空')
  fireEvent.change(screen.getByLabelText('点选材质'), { target: { value: '115' } })
  expect(cards()).toEqual(['N5501'])
  click('华橡')
  expect(cards()).toEqual(['B115'])
  expect(screen.getByLabelText('材质')).toHaveValue('')
})

it('在产人工检可直接选看整模并多人开工，卡片按同一来源列出全部在做人员', async () => {
  const live: Source = { ...finished, key: 'run:1:2', stage: 'MANUAL', group: 'LIVE', specification: 'A11507', material: 'N5501' }
  board.sources = [live, { ...live, key: 'run:8:9' }]
  board.employees.push({ id: 3, name: '丙工' })
  board.logs = [{ ...timer, id: 9, source: live, process: 'TRIM', employee_id: 3, employee_name: '丙工' }]
  update = cmd => {
    if (cmd.action === 'start') board.logs.push({ ...timer, source: live },
      { ...timer, id: 11, employee_id: 2, employee_name: '乙工', source: live })
  }
  await renderBoard()
  fireEvent.click(screen.getAllByRole('button', { name: /安排人工检/ })[0])
  const dialog = within(screen.getByRole('dialog'))
  for (const name of [/甲工/, /乙工/, /^看整模$/, /开始看整模（2人）/]) fireEvent.click(dialog.getByRole('button', { name }))
  await close()
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({ action: 'start', process: 'WHOLE', source_key: live.key, employee_ids: [1, 2] })
  expect(calls[0]).not.toHaveProperty('employee_id')
  expect(screen.getAllByRole('button', { name: /完工/ })).toHaveLength(2)
  expect(screen.getByText(/3 人在做.*丙工（修边）.*甲工（看整模）.*乙工（看整模）/)).toBeVisible()
})

it('一起开工后分别填包数，第一人完工保留第二人的输入', async () => {
  const c: Source = { ...finished, stage: 'MANUAL', customer: 'C', pieces_per_pack: 25 }
  board.sources = [c]
  update = cmd => {
    if (cmd.action === 'start') board.logs = board.employees.map((e, i) => ({
      ...timer, id: timer.id + i, employee_id: e.id, employee_name: e.name, source: c, process: 'CHECK',
    }))
    if (cmd.action === 'finish') board.logs = board.logs.map(row =>
      row.id === cmd.log_id ? { ...row, status: 'DONE' } : row)
  }
  await renderBoard()
  click(/安排人工检/)
  const dialog = within(screen.getByRole('dialog'))
  for (const name of [/甲工/, /乙工/, /开始初检（2人）/]) fireEvent.click(dialog.getByRole('button', { name }))
  await close()
  const inputs = screen.getAllByLabelText('包数（选填）')
  fireEvent.change(inputs[0], { target: { value: '2' } })
  fireEvent.change(inputs[1], { target: { value: '3' } })
  fireEvent.click(screen.getAllByRole('button', { name: /完工/ })[0])
  await waitFor(() => expect(screen.getByLabelText('包数（选填）')).toHaveValue('3'))
  click(/完工/)
  await waitFor(() => expect(calls).toHaveLength(3))
  expect(calls[1]).toMatchObject({ action: 'finish', log_id: 10, pack_count: 2 })
  expect(calls[2]).toMatchObject({ action: 'finish', log_id: 11, pack_count: 3 })
})

it.each(['WHOLE', 'CHOOSE'] as const)('%s 不锁死初检、修边、看整模', async stage => {
  board.sources = [{ ...finished, stage }]
  await renderBoard()
  click(stage === 'WHOLE' ? /安排看整模/ : '直接选工序')
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(dialog.getByRole('button', { name: /甲工/ }))
  for (const name of ['看整模', '修边', '初检']) {
    fireEvent.click(dialog.getByRole('button', { name }))
    expect(dialog.getByRole('button', { name: new RegExp('开始' + name) })).toBeEnabled()
  }
  click(/开始初检/)
  await close()
  expect(calls[0]).toMatchObject({ process: 'CHECK', employee_id: 1 })
})

it('艾斯霖完工可选填包数，修改时沿用原换算值，换产品清空旧包数', async () => {
  const c: Source = { ...finished, stage: 'MANUAL', customer: 'C', pieces_per_pack: 25 }
  const other = { ...c, key: 'run:9:9', product_id: 12, pieces_per_pack: 60 }
  board.sources = [c, other]
  board.logs = [{ ...timer, source: c, process: 'CHECK' }]
  update = cmd => {
    if (cmd.action === 'finish') {
      c.pieces_per_pack = 100
      board.logs = [{ ...board.logs[0], status: 'DONE', ended_at: '2026-12-18T03:30:00Z',
        pack_count: 3, pieces_per_pack_snapshot: 25, output_pieces: 75 }]
    }
  }
  await renderBoard()
  click(/甲工/)
  fireEvent.change(screen.getByLabelText('包数（选填）'), { target: { value: '3' } })
  expect(screen.getByText(/共 75 件/)).toBeVisible()
  click(/完工/)
  await screen.findByText('已完工')
  expect(calls[0]).toMatchObject({ action: 'finish', pack_count: 3, expected_pieces_per_pack: 25 })
  expect(calls[0]).not.toHaveProperty('output_pieces')
  click('最近记录')
  click('更正 / 补录产出')
  const edit = within(screen.getByRole('dialog'))
  fireEvent.change(edit.getByLabelText('包数（选填）'), { target: { value: '4' } })
  await waitFor(() => expect(edit.getByText(/共 100 件/)).toBeVisible())
  fireEvent.change(edit.getByLabelText(/产品、订单/), { target: { value: other.key } })
  expect(edit.getByLabelText('包数（选填）')).toHaveValue('')
  fireEvent.change(edit.getByLabelText('包数（选填）'), { target: { value: '2' } })
  expect(edit.getByText(/共 120 件/)).toBeVisible()
  click('保存更正')
  await close()
  expect(calls[1]).toMatchObject({ action: 'edit', source_key: other.key, pack_count: 2, expected_pieces_per_pack: 60 })
})

it('只在华橡筛选下支持无单开工，完工可按包或按件，切换单位清空数字', async () => {
  const b: Source = { ...product, key: 'product:6:B', customer: 'B', pieces_per_pack: 50 }
  board.sources = [b]
  update = cmd => {
    if (cmd.action === 'start') board.logs = [{ ...timer, process: 'CHECK', source: b, temporary: true }]
  }
  await renderBoard()
  expect(screen.queryByRole('button', { name: /华橡无单/ })).toBeNull()
  click('华橡')
  click(/华橡无单派工/)
  click(/选临时产品/)
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(dialog.getByRole('button', { name: /甲工/ }))
  click(/华橡 · 开始初检/)
  await close()
  expect(calls[0]).toMatchObject({ action: 'start', source_key: b.key, process: 'CHECK', temporary: true })
  fireEvent.change(screen.getByLabelText('件数（选填）'), { target: { value: '300' } })
  click('改填包数')
  expect(screen.getByLabelText('包数（选填）')).toHaveValue('')
  click('改填件数')
  fireEvent.change(screen.getByLabelText('件数（选填）'), { target: { value: '256' } })
  click(/完工/)
  await waitFor(() => expect(calls[1]).toMatchObject({ action: 'finish', output_pieces: 256 }))
  expect(calls[1]).not.toHaveProperty('pack_count')
})
