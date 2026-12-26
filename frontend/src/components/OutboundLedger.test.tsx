import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { OutboundLedger } from './OutboundLedger'

const api = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({
  apiFetch: api, toList: (data: unknown) => data,
  qualityApi: { listEmployees: async () => [] },
  orderApi: { list: async () => [] },
  productSpecificationApi: { list: async () => [{ id: 3, specification: 'A100', material: 'N' }] },
}))
Object.defineProperty(window, 'matchMedia', {
  writable: true, value: (media: string) => ({ media, matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

const sample = [30, 50].map((quantity, i) => ({
  line_id: i + 1, container_code: 'C' + i, quantity, remaining: quantity, used: 0, needs_check: i === 0,
  outbound_no: 'OUT-' + i, date: '2026-02-01T10:11:00+08:00', product_id: 3, product_code: 'P1',
  specification: 'A100', material: 'N', batch_no: 'LOT-' + i, uses: [],
}))

function show(readOnly = false) {
  api.mockReset()
  let saved: { request_id: string; packages: Array<{reference: string; sources: unknown[]}> }
  api.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.includes('ledger/')) return { count: 2, results: sample }
    if (init?.method === 'POST') {
      saved = JSON.parse(String(init.body))
      return {}
    }
    return { ...saved, packages: saved.packages.map((p, i) => ({ ...p, shipment_no: 'S' + i })) }
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(<QueryClientProvider client={client}><OutboundLedger readOnly={readOnly} /></QueryClientProvider>)
  fireEvent.click(screen.getByText('出库记录与补货'))
}
it('read-only sees old outgoing stock and can filter after the bin is empty', async () => {
  show(true)
  expect(await screen.findByText('OUT-0')).toBeVisible()
  expect(screen.queryByText('合包 / 拆包登记')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('筛选规格'), { target: { value: 'A100' } })
  fireEvent.click(screen.getByText('查询出库'))
  await waitFor(() => expect(api.mock.calls.some(([url]) => url.includes('specification=A100'))).toBe(true))
})
it('combines two manual lines, splits the second and reads actual packages back', async () => {
  show()
  fireEvent.click(await screen.findByLabelText('选择 OUT-0 C0'))
  fireEvent.click(screen.getByLabelText('选择 OUT-1 C1'))
  fireEvent.click(screen.getByText('合包 / 拆包登记'))
  fireEvent.change(screen.getByPlaceholderText('填写实际原因'), { target: { value: '合成需求' } })
  fireEvent.change(screen.getByLabelText('第1包凭据'), { target: { value: 'DEMO-A' } })
  fireEvent.change(screen.getByLabelText('第1包 OUT-1 C1'), { target: { value: '15' } })
  fireEvent.click(screen.getByText('再拆一包，带入剩余件数'))
  expect(screen.getByLabelText('第2包 OUT-1 C1')).toHaveDisplayValue('35')
  fireEvent.change(screen.getByLabelText('第2包凭据'), { target: { value: 'DEMO-B' } })
  const submit = screen.getByRole('button', { name: '确认已发出并登记' })
  expect(submit).toBeDisabled()
  fireEvent.click(screen.getByLabelText('已核查旧记录，本次分配的货没有重复登记实发'))
  fireEvent.click(submit)
  expect(await screen.findByText('实发已核实，库存未再次扣减')).toBeVisible()
  const posts = api.mock.calls.filter(([, opt]) => opt?.method === 'POST')
  expect(posts).toHaveLength(1)
  const body = JSON.parse(posts[0][1].body)
  expect(body.packages[0].sources).toEqual([{ line_id: 1, quantity: 30, expected_used: 0 }, { line_id: 2, quantity: 15, expected_used: 0 }])
  expect(body.packages[1].sources).toEqual([{ line_id: 2, quantity: 35, expected_used: 0 }])
}, 20000)
