import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BusinessAccessContext } from '../access'
import { QualityPage } from './QualityPage'

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({ matches: !query.includes('max-width'), media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })),
})
class ResizeObserverMock { observe() {} unobserve() {} disconnect() {} }
globalThis.ResizeObserver = ResizeObserverMock

const apiMocks = vi.hoisted(() => ({
  summary: vi.fn(),
  listEmployees: vi.fn(),
  listShipmentLedger: vi.fn(),
  listShipments: vi.fn(),
  listReworks: vi.fn(),
  listOrders: vi.fn(),
  listProcessCards: vi.fn(),
  listUnitWeights: vi.fn(),
  listShipmentBatches: vi.fn(),
  listReworkCases: vi.fn(),
  getReworkCase: vi.fn(),
  getShipmentBatch: vi.fn(),
}))

vi.mock('../api/client', () => ({
  qualityApi: {
    summary: apiMocks.summary,
    listEmployees: apiMocks.listEmployees,
    listShipmentLedger: apiMocks.listShipmentLedger,
    listShipments: apiMocks.listShipments,
    listReworks: apiMocks.listReworks,
  },
  orderApi: { list: apiMocks.listOrders },
  qualityWorkflowApi: {
    getShipmentBatch: apiMocks.getShipmentBatch,
    listProcessCards: apiMocks.listProcessCards,
    listUnitWeights: apiMocks.listUnitWeights,
    listShipmentBatches: apiMocks.listShipmentBatches,
    listReworkCases: apiMocks.listReworkCases,
    getReworkCase: apiMocks.getReworkCase,
    createAndConfirmShipmentBatch: vi.fn(),
    createProcessCard: vi.fn(),
    updateProcessCard: vi.fn(),
  },
  toList: (payload: any) => Array.isArray(payload) ? payload : payload.results || [],
  updateListRows: (payload: any, update: (rows: any[]) => any[]) => Array.isArray(payload)
    ? update(payload) : { ...payload, results: update(payload.results || []) },
}))

vi.mock('../components/QualityShippingWorkflow', () => ({ QualityShippingWorkflow: () => <div>流程卡区域</div> }))
vi.mock('../components/QualityWorkflowManagement', () => ({
  QualityWorkflowManagement: () => <div>出货管理区域</div>,
  ShipmentBatchReviewDrawer: ({ open, item }: any) => open ? <div>批次详情 {item?.shipment_no}</div> : null,
}))
vi.mock('../components/QualityFormDrawers', () => ({
  QualityShipmentDrawer: ({ open, mode, onSaved, onClose }: any) => open ? <div role="dialog" aria-label={mode === 'PIECES' ? '采购单件数出货' : '补录原出货'}><button onClick={async () => { await onSaved?.({ status: 'DRAFT' }); onClose() }}>模拟保存草稿</button><button onClick={async () => { await onSaved?.({ status: 'CONFIRMED' }); onClose() }}>模拟确认出货</button></div> : null,
  QualityEmployeeDrawer: () => null,
  QualityReworkDrawer: ({ open, rework }: any) => open ? <div role="dialog" aria-label="件数退货抽屉">{rework ? '修改原件数退货' : '选择原件数出货'}</div> : null,
}))
vi.mock('../components/QualityReturnReworkDrawer', () => ({
  QualityReturnReworkDrawer: ({ open, onBackfillShipment }: any) => open ? <div role="dialog" aria-label="整批退货抽屉"><span>整批退货候选</span><button onClick={onBackfillShipment}>补录原出货</button></div> : null,
  QualityReturnReworkAttemptDrawer: () => null,
  QualityReworkCaseDetailDrawer: ({ open, item }: any) => open ? <div>指定退回原单 {item?.case_no}</div> : null,
}))
vi.mock('../components/QualityFlowCardReturnDrawer', () => ({
  QualityFlowCardReturnDrawer: ({ open, onSaved, onClose }: any) => open ? <div role="dialog" aria-label="流程卡退货抽屉">流程卡退货扫码<button onClick={() => onSaved({ id: 123, case_no: 'R123', status: 'WAITING_REWORK' })}>模拟退货保存</button><button onClick={onClose}>关闭退货扫码</button></div> : null,
  QualityProcessCardReplacementDrawer: () => null,
}))

const weightedBatch = {
  id: 1,
  shipment_no: 'QS-20260820-WEIGHT',
  shipment_date: '2026-08-20',
  status: 'CONFIRMED',
  shipped_quantity: 300,
  net_weight_kg: '7.500',
  line_count: 1,
  inspectors: [{ id: 1, employee_no: 'Q01', name: '王品检', role: 'INSPECTOR', is_active: true }],
  lines: [],
}

describe('QualityPage unified shipment ledger', () => {
  it('opens an exact old return source independently of the recent list and dates', async () => {
    window.history.replaceState({}, '', '/quality?tab=reworks&rework_case_id=111&q=R111&date_from=2026-11-01&date_to=2026-11-05')
    apiMocks.getReworkCase.mockResolvedValue({ id: 111, case_no: 'R111', origin: 'CUSTOMER_RETURN', status: 'WAITING_REWORK' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    try {
      render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
      expect(await screen.findByText('指定退回原单 R111')).toBeInTheDocument()
      expect(apiMocks.getReworkCase).toHaveBeenCalledWith(111, expect.objectContaining({ signal: expect.anything() }))
      expect(apiMocks.listReworkCases).toHaveBeenCalledWith(expect.objectContaining({ page_size: 50, page: 1 }), expect.anything())
    } finally { window.history.replaceState({}, '', '/') }
  })
  beforeEach(() => {
    apiMocks.getShipmentBatch.mockResolvedValue(weightedBatch)
    apiMocks.summary.mockResolvedValue({
      totals: { inspection_quantity: 0, shipped_quantity: 300, returned_quantity: 0, reworked_quantity: 0, shipment_count: 1 },
      daily_trend: [], order_stats: [],
    })
    apiMocks.listEmployees.mockResolvedValue(weightedBatch.inspectors)
    apiMocks.listOrders.mockResolvedValue([])
    apiMocks.listShipments.mockResolvedValue([])
    apiMocks.listReworks.mockResolvedValue([])
    apiMocks.listProcessCards.mockResolvedValue([])
    apiMocks.listUnitWeights.mockResolvedValue([])
    apiMocks.listShipmentBatches.mockImplementation((filters: any) => filters?.status === 'DRAFT' ? [] : [weightedBatch])
    apiMocks.listReworkCases.mockResolvedValue([])
    apiMocks.listShipmentLedger.mockImplementation((filters: any) => filters?.shipment_status === 'DRAFT' ? [] : [
      {
        key: 'WEIGHTED:1', source_type: 'WEIGHTED', source_id: 1, status: 'CONFIRMED',
        shipment_no: weightedBatch.shipment_no, shipment_date: weightedBatch.shipment_date,
        order_nos: ['XB-001'], item_nos: ['10'], product_names: ['密封圈A'],
        specifications: ['20×30'], materials: ['NBR'], due_dates: ['2026-08-25'],
        inspectors: weightedBatch.inspectors, shipped_quantity: 300, net_weight_kg: '7.500',
        line_count: 1, batch: weightedBatch,
      },
      {
        key: 'LEGACY:1', source_type: 'LEGACY', source_id: 1, status: 'CONFIRMED',
        shipment_no: 'OLD-001', shipment_date: '2026-08-19', order_nos: ['OLD-ORDER'],
        product_names: ['历史产品'], specifications: ['旧规格'], materials: ['EPDM'],
        due_dates: [], inspectors: [], shipped_quantity: 20, net_weight_kg: null, line_count: 1,
        inspection_quantity: 25, qualified_quantity: 23, defective_quantity: 2,
        returned_quantity: 3, rework_count: 1,
        shipment: { id: 1, shipment_no: 'OLD-001' },
      },
    ])
  })

  it('exposes explicit piece shipment and return entrances without replacing weighted shipping', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: '采购单件数出货（无流程卡）' }))
    expect(await screen.findByRole('dialog', { name: '采购单件数出货' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '登记件数退货（无流程卡）' }))
    expect(await screen.findByText('选择原件数出货')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /新增出货/ })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '查看本期品检分析' })).not.toBeInTheDocument()
  })

  it.each([false, true])('only exposes the analysis return link to management accounts (%s)', async (canManageBusiness) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const analysisReturn = '/analytics?employee_id=123&tab=quality'
    window.history.replaceState({}, '', `/quality?return_to=${encodeURIComponent(analysisReturn)}`)
    try {
      render(<MemoryRouter><QueryClientProvider client={client}><App><BusinessAccessContext value={canManageBusiness}><QualityPage /></BusinessAccessContext></App></QueryClientProvider></MemoryRouter>)
      expect(await screen.findByRole('button', { name: /新增出货/ })).toBeEnabled()
      const link = screen.queryByRole('link', { name: '返回原来源筛选' })
      if (canManageBusiness) expect(link).toHaveAttribute('href', analysisReturn)
      else expect(link).not.toBeInTheDocument()
    } finally {
      window.history.replaceState({}, '', '/')
    }
  })

  it('shows weighted and legacy records once and opens weighted details', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)

    await userEvent.setup().click(await screen.findByRole('tab', { name: '每日出货' }))
    expect(await screen.findByText('QS-20260820-WEIGHT')).toBeInTheDocument()
    expect(screen.getByText('OLD-001')).toBeInTheDocument()
    expect(screen.getByText('件数出货')).toBeInTheDocument()
    expect(screen.queryByText('历史出货')).not.toBeInTheDocument()
    expect(screen.getByText('密封圈A')).toBeInTheDocument()
    expect(screen.getByText('20×30 · NBR')).toBeInTheDocument()
    expect(screen.getByText('7.5 kg')).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: '质检 / 合格 / 不良' })).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: '显示完整出货字段（人员、退回、质检）' }))
    const legacyRow = screen.getByText('OLD-001').closest('tr')
    expect(legacyRow).toHaveTextContent('25 / 23 / 2')
    expect(legacyRow).toHaveTextContent('3')
    expect(legacyRow).toHaveTextContent('1 次')

    await userEvent.setup().click(screen.getAllByRole('button', { name: /查看明细/ })[0])
    expect(await screen.findByText('批次详情 QS-20260820-WEIGHT')).toBeInTheDocument()
    expect(apiMocks.getShipmentBatch).toHaveBeenCalledWith(1)
  })

  it('passes keyword and status filters to the unified ledger and batch APIs', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await screen.findByText('品检出货与退货返工')
    await userEvent.setup().click(await screen.findByRole('tab', { name: '每日出货' }))

    await userEvent.setup().type(screen.getByPlaceholderText('搜索出货单、流程卡号、订单、产品、规格、材质或品检员'), 'NBR')
    await waitFor(() => expect(apiMocks.listShipmentLedger).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'NBR', shipment_status: 'CONFIRMED' }),
      expect.objectContaining({ signal: expect.anything() }),
    ))
    expect(apiMocks.listShipmentBatches).toHaveBeenCalledWith(
      expect.objectContaining({ ordering: '-shipment_date', page_size: 200 }),
      expect.objectContaining({ signal: expect.anything() }),
    )

    await userEvent.setup().click(screen.getByText('已确认出货'))
    await userEvent.setup().click(await screen.findByText('草稿 / 待确认'))
    await waitFor(() => {
      expect(apiMocks.listShipmentLedger).toHaveBeenLastCalledWith(
        expect.objectContaining({ shipment_status: 'DRAFT' }),
        expect.objectContaining({ signal: expect.anything() }),
      )
    })
  })

  it('reopens return selection only after the backfilled shipment is confirmed, not when saved as a draft', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await screen.findByText('品检出货与退货返工')

    fireEvent.click(screen.getByRole('button', { name: /登记整批退货返工/ }))
    fireEvent.click(await screen.findByRole('button', { name: '补录原出货' }))
    fireEvent.click(await screen.findByRole('button', { name: '模拟保存草稿' }))
    expect(await screen.findByText(/原出货目前仍是草稿/)).toBeInTheDocument()
    expect(screen.queryByText('整批退货候选')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /登记整批退货返工/ }))
    fireEvent.click(await screen.findByRole('button', { name: '补录原出货' }))
    fireEvent.click(await screen.findByRole('button', { name: '模拟确认出货' }))
    expect(await screen.findByText('整批退货候选')).toBeInTheDocument()
  }, 30_000)

  it('does not download the complete confirmed-shipment history when scan return opens', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await screen.findByText('品检出货与退货返工')

    const completeHistoryCallCount = () => apiMocks.listShipmentBatches.mock.calls.filter(([filters]) => (
      filters?.status === 'CONFIRMED'
      && filters?.ordering === '-shipment_date'
      && filters?.page_size === 200
      && filters?.date_from == null
      && filters?.date_to == null
    )).length
    const beforeOpen = completeHistoryCallCount()

    fireEvent.click(screen.getAllByRole('button', { name: /扫码登记退货/ })[0])
    expect(await screen.findByText('流程卡退货扫码')).toBeInTheDocument()
    expect(completeHistoryCallCount()).toBe(beforeOpen)
  })

  it('defers dirty history refreshes until a continuous scan session closes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await waitFor(() => expect(apiMocks.listProcessCards).toHaveBeenCalled())
    await waitFor(() => expect(client.isFetching()).toBe(0))
    fireEvent.click(screen.getAllByRole('button', { name: /扫码登记退货/ })[0])
    const saves = await screen.findByRole('button', { name: '模拟退货保存' })
    const requests = () => [apiMocks.listProcessCards, apiMocks.listReworkCases, apiMocks.listShipmentLedger, apiMocks.summary, apiMocks.listOrders].map((mock) => mock.mock.calls.length)
    const before = requests()
    fireEvent.click(saves)
    fireEvent.click(saves)
    await client.invalidateQueries({ queryKey: ['quality'] })
    expect(requests()).toEqual(before)
    fireEvent.click(screen.getByRole('button', { name: '关闭退货扫码' }))
    await waitFor(() => expect(apiMocks.listProcessCards.mock.calls.length).toBe(before[0] + 1))
    await waitFor(() => expect(apiMocks.listReworkCases.mock.calls.length).toBe(before[1] + 1))
  })

  it('keeps order options loading for non-scanning piece shipments', async () => {
    let orderSignal: AbortSignal | undefined
    let finishOrders: ((rows: unknown[]) => void) | undefined
    apiMocks.listOrders.mockImplementation((_filters: unknown, init: RequestInit) => {
      orderSignal = init.signal as AbortSignal
      return new Promise((resolve) => { finishOrders = resolve })
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await waitFor(() => expect(orderSignal).toBeDefined())
    fireEvent.click(screen.getByRole('button', { name: '采购单件数出货（无流程卡）' }))
    expect(await screen.findByRole('dialog', { name: '采购单件数出货' })).toBeInTheDocument()
    expect(orderSignal!.aborted).toBe(false)
    finishOrders!([])
    await waitFor(() => expect(client.isFetching()).toBe(0))
  })

  it('filters return cases by source shipment, order, specification and material', async () => {
    const cases = [
      { id: 1, case_no: 'R1', origin: 'CUSTOMER_RETURN', opened_on: '2026-08-21', status: 'OPEN', reason_category: 'OTHER', source: { shipment_no: 'QS-NBR', order_no: 'XB-NBR', item_no: '11', product_name: '油封圈', specification: 'Φ32×18', material: 'NBR-T3', shipment_unit_no: 1, total_batches: 2, pieces_per_batch: 100, single_batch_net_weight_kg: '1.000' } },
      { id: 2, case_no: 'R2', origin: 'CUSTOMER_RETURN', opened_on: '2026-08-21', status: 'OPEN', reason_category: 'OTHER', source: { shipment_no: 'QS-EPDM', order_no: 'XB-EPDM', item_no: '12', product_name: '垫片', specification: '20×30', material: 'EPDM', shipment_unit_no: 1, total_batches: 2, pieces_per_batch: 100, single_batch_net_weight_kg: '1.000' } },
    ]
    apiMocks.listReworkCases.mockImplementation(({ q }) => Promise.resolve({ count: q ? 1 : 2, results: q ? cases.slice(0, 1) : cases }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><App><QualityPage /></App></QueryClientProvider></MemoryRouter>)
    await userEvent.setup().click(await screen.findByRole('tab', { name: '退货返工' }))
    expect(await screen.findByText('QS-NBR · XB-NBR / 11')).toBeInTheDocument()
    expect(screen.getByText('QS-EPDM · XB-EPDM / 12')).toBeInTheDocument()

    await userEvent.setup().type(screen.getByPlaceholderText('搜索出货单、流程卡号、订单、产品、规格、材质或品检员'), 'NBR-T3')
    await waitFor(() => expect(screen.queryByText('QS-EPDM · XB-EPDM / 12')).not.toBeInTheDocument())
    expect(await screen.findByText('QS-NBR · XB-NBR / 11')).toBeInTheDocument()
    expect(apiMocks.listReworkCases).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'NBR-T3', page: 1, page_size: 50 }), expect.anything())
  })
})
