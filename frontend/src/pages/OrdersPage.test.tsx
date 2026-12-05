import { App, Grid } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { Order } from '../types'
import { OrdersPage } from './OrdersPage'

const apiMocks = vi.hoisted(() => ({ listOrders: vi.fn(), listReceipts: vi.fn() }))
vi.mock('../api/client', () => ({
  orderApi: { list: apiMocks.listOrders },
  materialReceiptApi: { list: apiMocks.listReceipts },
  toList: <T,>(payload: T[]) => payload,
}))
vi.mock('../components/OrderFormDrawer', () => ({ OrderFormDrawer: () => null }))
vi.mock('../components/MaterialReceiptDrawer', () => ({ MaterialReceiptDrawer: () => null }))
vi.mock('../components/BusinessImportDrawer', () => ({ BusinessImportDrawer: () => null }))
vi.mock('../components/BusinessImportHistoryDrawer', () => ({ BusinessImportHistoryDrawer: () => null }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
class ResizeObserverMock { observe() {} unobserve() {} disconnect() {} }
globalThis.ResizeObserver = ResizeObserverMock

function pageResponse(page = 1, pageSize = 20) {
  return {
    count: 50, next: page * pageSize < 50 ? `/orders/?page=${page + 1}` : null,
    previous: page > 1 ? `/orders/?page=${page - 1}` : null,
    results: Array.from({ length: Math.min(pageSize, 50 - (page - 1) * pageSize) }, (_, index) => {
      const id = (page - 1) * pageSize + index + 1
      return {
        id, order_no: `TEST-ORDER-${String(id).padStart(3, '0')}`, item_no: '5', specification: '240',
        material: 'N7200', product_name: 'O型圈', order_quantity: 1_000,
        order_date: '2026-10-01', due_date: '2026-10-30', status: 'OPEN',
        material_status: 'NOT_RECEIVED', process_card_status: 'RECEIVED',
        process_card_text: `CARD-${String(id).padStart(3, '0')}`, process_card_count: 1,
      }
    }),
  }
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><App><OrdersPage /></App></QueryClientProvider>)
}

describe('order server pagination and table navigation', () => {
  beforeEach(() => {
    apiMocks.listOrders.mockReset().mockImplementation(({ page = 1, page_size = 20 }) => Promise.resolve(pageResponse(page, page_size)))
    apiMocks.listReceipts.mockReset().mockResolvedValue({ count: 0, results: [] })
    vi.spyOn(Grid, 'useBreakpoint').mockReturnValue({ md: true, lg: true, xl: true })
  })
  afterEach(() => { cleanup(); vi.restoreAllMocks() })

  it('moves to pages 2 and 3 without treating the existing due-date sorter as a sort event', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('2'))
    expect(await screen.findByText('TEST-ORDER-021 / 5')).toBeInTheDocument()
    expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 2, page_size: 20, ordering: 'due_date,process_card_status,order_date' }),
      expect.objectContaining({ signal: expect.anything() }),
    )
    await user.click(screen.getByTitle('3'))
    expect(await screen.findByText('TEST-ORDER-041 / 5')).toBeInTheDocument()
    expect(screen.getByTitle('3')).toHaveClass('ant-pagination-item-active')
    expect(screen.queryByText('TEST-ORDER-001 / 5')).not.toBeInTheDocument()
    await user.click(screen.getByTitle('Previous Page').querySelector('button')!)
    expect(await screen.findByText('TEST-ORDER-021 / 5')).toBeInTheDocument()
  })

  it('keeps pagination and the previous rows visible while the next page loads', async () => {
    const user = userEvent.setup()
    let resolveNextPage: (value: ReturnType<typeof pageResponse>) => void = () => {}
    apiMocks.listOrders.mockImplementation(({ page }) => page === 2
      ? new Promise((resolve) => { resolveNextPage = resolve }) : Promise.resolve(pageResponse()))
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('2'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 2 }), expect.anything(),
    ))
    expect(screen.getByTitle('2')).toHaveClass('ant-pagination-item-active')
    expect(screen.getByText('TEST-ORDER-001 / 5')).toBeInTheDocument()
    expect(document.querySelector('.orders-table .ant-spin-spinning')).toBeInTheDocument()
    await act(async () => { resolveNextPage(pageResponse(2)) })
    expect(await screen.findByText('TEST-ORDER-021 / 5')).toBeInTheDocument()
    expect(screen.queryByText('TEST-ORDER-001 / 5')).not.toBeInTheDocument()
  })

  it('resets the page for a genuine column sort, not for pagination', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('2'))
    await screen.findByText('TEST-ORDER-021 / 5')
    await user.click(screen.getByRole('columnheader', { name: /交期/ }))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, ordering: '-due_date,process_card_status,order_date' }), expect.anything(),
    ))
    expect(await screen.findByText('TEST-ORDER-001 / 5')).toBeInTheDocument()
  })

  it('resets the page when search criteria change and retains the sorting choice', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('3'))
    await screen.findByText('TEST-ORDER-041 / 5')
    await user.type(screen.getByPlaceholderText('搜索订单号、项次、产品、规格、材质或批次'), '240 N7200')
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, q: '240 N7200', ordering: 'due_date,process_card_status,order_date' }),
      expect.anything(),
    ))
  })

  it('does not display the previous product results while a different search loads', async () => {
    const user = userEvent.setup()
    let resolveSearch: (value: ReturnType<typeof pageResponse>) => void = () => {}
    apiMocks.listOrders.mockImplementation(({ page, page_size, q }) => q
      ? new Promise((resolve) => { resolveSearch = resolve }) : Promise.resolve(pageResponse(page, page_size)))
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('3'))
    await screen.findByText('TEST-ORDER-041 / 5')
    await user.type(screen.getByPlaceholderText('搜索订单号、项次、产品、规格、材质或批次'), '449')
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, q: '449' }), expect.anything(),
    ))
    expect(screen.queryByText('TEST-ORDER-041 / 5')).not.toBeInTheDocument()
    expect(screen.queryByText('TEST-ORDER-001 / 5')).not.toBeInTheDocument()
    await act(async () => { resolveSearch(pageResponse()) })
    expect(await screen.findByText('TEST-ORDER-001 / 5')).toBeInTheDocument()
  })

  it.each([false, true])('resets pagination and removes stale rows when production filtering changes (mobile: %s)', async (mobile) => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: !mobile, lg: !mobile, xl: !mobile })
    const user = userEvent.setup()
    let resolveFilter: (value: ReturnType<typeof pageResponse>) => void = () => {}
    apiMocks.listOrders.mockImplementation(({ page, page_size, production_required }) => production_required === true
      ? new Promise((resolve) => { resolveFilter = resolve }) : Promise.resolve(pageResponse(page, page_size)))
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('3'))
    await screen.findByText('TEST-ORDER-041 / 5')
    await user.click(screen.getByRole('combobox', { name: '生产安排筛选' }))
    await user.click(await screen.findByText('需要生产'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, production_required: true, status: 'OPEN' }), expect.anything(),
    ))
    expect(screen.queryByText('TEST-ORDER-041 / 5')).not.toBeInTheDocument()
    await act(async () => { resolveFilter({ count: 0, next: null, previous: null, results: [] }) })
    expect(screen.queryByText('TEST-ORDER-041 / 5')).not.toBeInTheDocument()
    await user.click(screen.getByRole('combobox', { name: '生产安排筛选' }))
    await user.click(await screen.findByText('无需生产'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, production_required: false }), expect.anything(),
    ))
  })

  it.each([false, true])('resets to page 1 when page size changes and keeps the size selector (mobile: %s)', async (mobile) => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: !mobile, lg: !mobile, xl: !mobile })
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('3'))
    await screen.findByText('TEST-ORDER-041 / 5')
    await user.click(document.querySelector('.ant-pagination-options .ant-select')!)
    await user.click(await screen.findByText('100 / page'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, page_size: 100 }), expect.anything(),
    ))
    expect(await screen.findByText('TEST-ORDER-001 / 5')).toBeInTheDocument()
    expect(document.querySelector('.ant-pagination-options .ant-select')).toBeInTheDocument()
    await user.click(document.querySelector('.ant-pagination-options .ant-select')!)
    await user.click(await screen.findByText('20 / page'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenLastCalledWith(
      expect.objectContaining({ page: 1, page_size: 20 }), expect.anything(),
    ))
    expect(screen.getByTitle('3')).toBeInTheDocument()
  })

  it.each([false, true])('uses one sufficient-material filter, resets pagination and accepts cached excess status (mobile: %s)', async (mobile) => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: !mobile, lg: !mobile, xl: !mobile })
    const user = userEvent.setup()
    let resolveFilter: (value: unknown) => void = () => {}
    apiMocks.listOrders.mockImplementation(({ page, page_size, material_status }) => material_status === 'SUFFICIENT'
      ? new Promise(resolve => { resolveFilter = resolve }) : Promise.resolve(pageResponse(page, page_size)))
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await user.click(screen.getByTitle('3'))
    await screen.findByText('TEST-ORDER-041 / 5')
    await user.click(screen.getByRole('combobox', { name: '胶料状态筛选' }))
    expect(screen.queryByText('超额到料')).not.toBeInTheDocument()
    await user.click(await screen.findByText('已发够'))
    await waitFor(() => expect(apiMocks.listOrders).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, material_status: 'SUFFICIENT' }), expect.anything(),
    ))
    expect(screen.queryByText('TEST-ORDER-041 / 5')).not.toBeInTheDocument()
    await act(async () => resolveFilter({ count: 2, next: null, previous: null,
      results: pageResponse().results.slice(0, 2).map((row, index) => ({
        ...row, material_status: index === 0 ? 'SUFFICIENT' : 'OVER',
      })),
    }))
    await screen.findByText('TEST-ORDER-001 / 5')
    expect(screen.getByText('TEST-ORDER-002 / 5')).toBeInTheDocument()
    expect(screen.queryByText('超额到料')).not.toBeInTheDocument()
    if (!mobile) await user.click(screen.getByRole('button', { name: /全部字段/ }))
    expect(document.querySelectorAll('.ant-tag-green, .ant-tag-success').length).toBeGreaterThanOrEqual(2)
    if (mobile) expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('fixes the four identity columns on the left and renders a sticky header on desktop', async () => {
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    expect(screen.queryByRole('columnheader', { name: '流程卡' })).not.toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole('button', { name: /全部字段/ }))
    for (const name of ['订单号 / 项次', '流程卡', '规格 / 产品', '材质']) {
      expect(screen.getByRole('columnheader', { name })).toHaveClass('ant-table-cell-fix-start')
    }
    expect(document.querySelector('.orders-table .ant-table-sticky-holder')).toBeInTheDocument()
  })

  it('supports mobile pagination without a horizontal table', async () => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: false, lg: false, xl: false })
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    await user.click(screen.getByTitle('3'))
    expect(await screen.findByText('TEST-ORDER-041 / 5')).toBeInTheDocument()
    expect(screen.getByTitle('3')).toHaveClass('ant-pagination-item-active')
    expect(screen.queryByText('TEST-ORDER-001 / 5')).not.toBeInTheDocument()
  })

  it.each([false, true])('shows cavity counts and plans molds only from effective cavities and the production balance (mobile: %s)', async (mobile) => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: !mobile, lg: !mobile, xl: !mobile })
    const product = (total_cavities: string, effective_cavities: string) => ({
      id: 1, product_name: '合成产品', is_active: true, total_cavities, effective_cavities,
    })
    const cases: Partial<Order>[] = [
      { product_specification: product('１６孔', '14.0') },
      { product_specification: product('16', '') },
      { product_specification: product('', '16') },
      { product_specification: product('16', '14/16') },
      { product_specification: product('16', '18') },
      { product_specification: null },
      { product_specification: product('16', '0') },
      { product_specification: product('16', '14'), production_remaining_quantity: undefined },
      { product_specification: product('16', '14'), production_remaining_quantity: 0, production_requirement_status: 'DELIVERY_COMPLETE' },
      { product_specification: product('16', '14'), production_remaining_quantity: 0, production_requirement_status: 'PRODUCTION_COMPLETE' },
      { product_specification: product('16', '14'), production_remaining_quantity: 1 },
    ]
    apiMocks.listOrders.mockResolvedValue({ count: cases.length, next: null, previous: null,
      results: cases.map((fields, index) => ({ ...pageResponse().results[index], order_quantity: 10_001,
        produced_quantity: 4_001, weighted_remaining_quantity: 900, production_remaining_quantity: 6_000,
        ...fields,
      })),
    })
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    const quantity = (index: number) => within(document.querySelectorAll<HTMLElement>('.order-quantity')[index])
    expect(quantity(0).getByText('10,001 件')).toBeInTheDocument()
    expect(quantity(0).getByText('总 16 孔 · 有效 14 孔')).toBeInTheDocument()
    expect(quantity(0).getByText('还需 450 模')).toBeInTheDocument()
    expect(quantity(0).getByText('含 5% 不良预留')).toBeInTheDocument()
    expect(quantity(0).getByText('16 孔 · 注意上机搭配')).toBeInTheDocument()
    expect(quantity(1).getByText('总 16 孔 · 有效孔未登记')).toBeInTheDocument()
    expect(quantity(1).getByText('16 孔 · 注意上机搭配')).toBeInTheDocument()
    expect(quantity(2).getByText('总孔未登记 · 有效 16 孔')).toBeInTheDocument()
    expect(quantity(2).getByText('还需 394 模')).toBeInTheDocument()
    expect(quantity(2).queryByText(/上机搭配/)).not.toBeInTheDocument()
    expect(quantity(3).getByText('总 16 孔 · 有效孔待核')).toBeInTheDocument()
    expect(quantity(4).getByText('有效孔超过总孔，待核')).toBeInTheDocument()
    expect(quantity(5).getByText('未关联产品资料')).toBeInTheDocument()
    for (const index of [1, 3, 4, 5, 6, 7, 8, 9]) {
      expect(quantity(index).queryByText(/还需 .* 模/)).not.toBeInTheDocument()
    }
    for (const index of [8, 9]) {
      expect(quantity(index).getByText('16 孔模具')).toBeInTheDocument()
      expect(quantity(index).queryByText(/上机搭配/)).not.toBeInTheDocument()
    }
    expect(quantity(10).getByText('还需 1 模')).toBeInTheDocument()
  })

  it.each([false, true])('shows yield and missing-production states on completed orders (mobile: %s)', async (mobile) => {
    vi.mocked(Grid.useBreakpoint).mockReturnValue({ md: !mobile, lg: !mobile, xl: !mobile })
    apiMocks.listOrders.mockImplementation(({ status }) => Promise.resolve({ count: 2, next: null, previous: null,
      results: pageResponse().results.slice(0, 2).map((row, index) => ({ ...row, status,
        product_specification: index === 0 ? { id: 1, product_name: '合成产品', is_active: true, total_cavities: '16', effective_cavities: '14' } : null,
        production_remaining_quantity: 100,
        final_yield: index === 0
          ? { status: 'READY', combined: true, yield_percent: '92.50', over_100: false }
          : { status: 'NO_PRODUCTION', yield_percent: null },
      })),
    }))
    renderPage()
    await screen.findByText('TEST-ORDER-001 / 5')
    await userEvent.click(screen.getByRole('tab', { name: '已完成订单' }))
    expect(await screen.findByText('合并良品率 92.50%')).toBeInTheDocument()
    expect(screen.getByText('未记录生产数量')).toBeInTheDocument()
    expect(screen.queryByText('0.00%')).not.toBeInTheDocument()
    expect(screen.getByText('16 孔模具')).toBeInTheDocument()
    expect(screen.queryByText(/上机搭配|还需 .* 模/)).not.toBeInTheDocument()
    if (!mobile) expect(screen.getByRole('columnheader', { name: '良品率' })).toBeInTheDocument()
    else expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })
})
