import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { BusinessAccessContext } from '../access'
import type { ProductionRun } from '../types'
import { ProductionLogDrawer } from './ProductionLogDrawer'

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

class ResizeObserverMock {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverMock

const apiMocks = vi.hoisted(() => {
  class MockApiError extends Error {
    status: number
    data: any

    constructor(status: number, message: string, data?: any) {
      super(message)
      this.status = status
      this.data = data
    }
  }
  return {
    ApiError: MockApiError,
    startRun: vi.fn(),
    completeRun: vi.fn(),
    cancelRun: vi.fn(),
    updateRun: vi.fn(),
    addLog: vi.fn(),
    updateLog: vi.fn(),
    settleRun: vi.fn(),
  }
})

vi.mock('../api/client', () => ({
  apiFetch: vi.fn(async () => ({ layout: null, points: [] })),
  ApiError: apiMocks.ApiError,
  productionApi: {
    startRun: apiMocks.startRun,
    completeRun: apiMocks.completeRun,
    cancelRun: apiMocks.cancelRun,
    updateRun: apiMocks.updateRun,
    addLog: apiMocks.addLog,
    updateLog: apiMocks.updateLog,
    settleRun: apiMocks.settleRun,
  },
}))

const plannedRun = {
  id: 31,
  station: {
    id: 1,
    code: '1',
    group: 'A',
    position_no: 1,
    is_active: true,
    machine: { id: 5, code: '1', name: '1号机台', is_active: true },
  },
  order_no: 'PLAN-031',
  specification: '密封圈',
  material: 'NBR',
  mold: { id: 18, asset_code: 'MOLD-018', model_code: 'MODEL-018', product_name: '密封圈模具', status: 'IN_STOCK' },
  order_quantity: 1000,
  cavities: 4,
  estimated_defect_rate: '3.00',
  planned_mold_count: 258,
  estimated_hours: '8.00',
  status: 'PLANNED',
  daily_logs: [],
  produced_mold_count: 0,
  progress_percent: '0.00',
  remaining_mold_count: 258,
} as ProductionRun

function renderDrawer(run = plannedRun, onRequestCompleteAndPutaway?: (result: ProductionRun) => void, canManageBusiness = false) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')
  const onRunChange = vi.fn()
  render(
    <QueryClientProvider client={queryClient}>
      <App>
        <BusinessAccessContext value={canManageBusiness}>
          <ProductionLogDrawer open run={run} onClose={vi.fn()} onEdit={vi.fn()} onRunChange={onRunChange} onRequestCompleteAndPutaway={onRequestCompleteAndPutaway} />
        </BusinessAccessContext>
      </App>
    </QueryClientProvider>,
  )
  return { invalidateSpy, onRunChange }
}

async function confirmStart(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: /确认上机/ }))
  const confirmationButtons = await screen.findAllByRole('button', { name: /确认上机/ })
  await user.click(confirmationButtons[confirmationButtons.length - 1])
}

describe('ProductionLogDrawer planned start', () => {
  beforeEach(() => {
    apiMocks.startRun.mockReset()
    apiMocks.completeRun.mockReset()
    apiMocks.cancelRun.mockReset()
    apiMocks.updateRun.mockReset()
    apiMocks.addLog.mockReset()
    apiMocks.updateLog.mockReset()
    apiMocks.settleRun.mockReset()
  })

  it.each([false, true])('applies the management capability to settlements while keeping final yield available (%s)', (canManageBusiness) => {
    renderDrawer({
      ...plannedRun, status: 'COMPLETED', loaded_at: '2026-12-01T00:00:00+08:00',
      unloaded_at: '2026-12-01T08:00:00+08:00', is_settled: true, profit: '9876.00',
    }, undefined, canManageBusiness)
    expect(screen.getByRole('button', { name: '确认最终良率' })).toBeInTheDocument()
    if (canManageBusiness) {
      expect(screen.getByRole('button', { name: /更新结算/ })).toBeInTheDocument()
      expect(screen.getAllByText('¥9,876').length).toBeGreaterThan(0)
    } else {
      expect(screen.queryByRole('button', { name: /更新结算/ })).not.toBeInTheDocument()
      expect(screen.queryByText('¥9,876')).not.toBeInTheDocument()
    }
  })

  it('shows all saved production parameters without opening the editor or using current product values', () => {
    renderDrawer({ ...plannedRun, compound_size: '长321mm×厚4mm', large_strip_weight_g: '21.00', large_strip_count: 5, small_strip_weight_g: '11.00', small_strip_count: 2, curing_seconds: 60, operator: '作业员甲', notes: '任务当时备注', product_specification: { id: 1, product_name: '当前参考', is_active: true, large_strip_weight_g: '99', large_strip_count: 10 } })
    for (const value of ['大条条重', '21 g', '大条数量', '5 条', '小条条重', '11 g', '小条数量', '2 条', '一模排料总重', '127 g', '长321mm×厚4mm', '4 孔', '60 秒', '8 小时', '1,000 件', '3 %', '作业员甲', '任务当时备注']) {
      expect(screen.getByText(value)).toBeInTheDocument()
    }
    expect(screen.queryByText('99 g')).not.toBeInTheDocument()
    expect(apiMocks.updateRun).not.toHaveBeenCalled()
  })

  it('confirms a planned mold on-machine and refreshes all linked caches', async () => {
    const running = { ...plannedRun, status: 'RUNNING' as const, loaded_at: new Date().toISOString(), mold: { ...plannedRun.mold!, status: 'ON_MACHINE' as const } }
    apiMocks.startRun.mockResolvedValue(running)
    const user = userEvent.setup()
    const { invalidateSpy, onRunChange } = renderDrawer()

    expect(screen.getByText('待上机')).toBeInTheDocument()
    expect(screen.getByText('MODEL-018')).toBeInTheDocument()
    await confirmStart(user)

    await waitFor(() => expect(apiMocks.startRun).toHaveBeenCalledTimes(1))
    expect(apiMocks.startRun.mock.calls[0][0]).toBe(plannedRun.id)
    expect(apiMocks.startRun.mock.calls[0][1]).toMatchObject({ confirm_warnings: false })
    expect(apiMocks.startRun.mock.calls[0][1].loaded_at).toEqual(expect.any(String))
    expect(onRunChange).toHaveBeenCalledWith(running)
    const refreshedKeys = invalidateSpy.mock.calls.map(([filters]) => filters?.queryKey?.[0])
    expect(refreshedKeys).toEqual(expect.arrayContaining(['production', 'molds', 'mold', 'racks', 'slots', 'machines', 'analytics']))
  })

  it('requires a second confirmation when leaving a stacked rack position', async () => {
    const warning = '上叠位置仍有模具，请先检查现场。'
    const running = { ...plannedRun, status: 'RUNNING' as const, loaded_at: new Date().toISOString(), mold: { ...plannedRun.mold!, status: 'ON_MACHINE' as const } }
    apiMocks.startRun
      .mockRejectedValueOnce(new apiMocks.ApiError(409, '需要确认叠放风险', { warnings: [warning] }))
      .mockResolvedValueOnce(running)
    const user = userEvent.setup()
    renderDrawer()

    await confirmStart(user)
    expect(await screen.findByText(warning)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '已检查叠放风险，确认上机' }))

    await waitFor(() => expect(apiMocks.startRun).toHaveBeenCalledTimes(2))
    const firstPayload = apiMocks.startRun.mock.calls[0][1]
    const confirmedPayload = apiMocks.startRun.mock.calls[1][1]
    expect(confirmedPayload).toMatchObject({ loaded_at: firstPayload.loaded_at, confirm_warnings: true })
  })

  it('does not offer an executable start action until the plan has a mold', () => {
    renderDrawer({ ...plannedRun, mold: null })
    expect(screen.getByText('正式上机前请补全机台和具体模具')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /确认上机/ })).toBeDisabled()
  })

  it('records a material change without confusing it with stopping or putting the mold away', async () => {
    const running = { ...plannedRun, status: 'RUNNING' as const, loaded_at: new Date().toISOString(), mold: { ...plannedRun.mold!, status: 'ON_MACHINE' as const } }
    const changed = { ...running, material_changed_at: new Date().toISOString() }
    apiMocks.updateRun.mockResolvedValue(changed)
    const user = userEvent.setup()
    const { invalidateSpy, onRunChange } = renderDrawer(running)

    expect(screen.getByRole('button', { name: /停机 \/ 结束生产/ })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /记录当前换料时间/ }))

    await waitFor(() => expect(apiMocks.updateRun).toHaveBeenCalledWith(running.id, { material_changed_at: expect.any(String) }))
    expect(onRunChange).toHaveBeenCalledWith(changed)
    const refreshedKeys = invalidateSpy.mock.calls.map(([filters]) => filters?.queryKey?.[0])
    expect(refreshedKeys).toEqual(expect.arrayContaining(['production', 'analytics']))
  }, 15_000)

  it('opens the atomic finish-and-putaway flow without first completing the run', async () => {
    const running = { ...plannedRun, status: 'RUNNING' as const, loaded_at: new Date().toISOString(), mold: { ...plannedRun.mold!, status: 'ON_MACHINE' as const } }
    const onRequestCompleteAndPutaway = vi.fn()
    const user = userEvent.setup()
    const { onRunChange } = renderDrawer(running, onRequestCompleteAndPutaway)

    await user.click(screen.getByRole('button', { name: /结束生产并下机归位/ }))
    expect(onRequestCompleteAndPutaway).toHaveBeenCalledWith(running)
    expect(apiMocks.completeRun).not.toHaveBeenCalled()
    expect(onRunChange).not.toHaveBeenCalled()
  })

  it('requires a reason and cancels the entire mistaken run with linked cache refreshes', async () => {
    const running = { ...plannedRun, status: 'RUNNING' as const, loaded_at: new Date().toISOString(), mold: { ...plannedRun.mold!, status: 'ON_MACHINE' as const } }
    const cancelled = { ...running, status: 'CANCELLED' as const, unloaded_at: new Date().toISOString(), produced_mold_count: 0 }
    apiMocks.cancelRun.mockResolvedValue(cancelled)
    const user = userEvent.setup()
    const { invalidateSpy, onRunChange } = renderDrawer(running)

    await user.click(screen.getByRole('button', { name: /取消误录任务/ }))
    expect((await screen.findAllByText('取消整个误录生产任务？')).length).toBeGreaterThan(0)
    expect(screen.getByText(/全部生产记录将作废/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '确认取消任务' }))
    expect(apiMocks.cancelRun).not.toHaveBeenCalled()

    await user.type(screen.getByPlaceholderText(/请填写取消原因/), '误建到每日生产台账')
    await user.click(screen.getByRole('button', { name: '确认取消任务' }))

    await waitFor(() => expect(apiMocks.cancelRun).toHaveBeenCalledWith(running.id, '误建到每日生产台账'))
    expect(onRunChange).toHaveBeenCalledWith(cancelled)
    const refreshedKeys = invalidateSpy.mock.calls.map(([filters]) => filters?.queryKey?.[0])
    expect(refreshedKeys).toEqual(expect.arrayContaining(['production', 'orders', 'analytics']))
  }, 30_000)
})
