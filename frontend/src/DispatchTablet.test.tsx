import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { App } from './App'
import { useCanManageBusiness, useReadOnly } from './access'
import { apiFetch, authApi } from './api/client'

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (media: string) => ({
    media, matches: false, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }),
})

vi.mock('./api/client', async importOriginal => ({
  ...await importOriginal<typeof import('./api/client')>(),
  authApi: { session: vi.fn() },
  apiFetch: vi.fn(),
  moldApi: { list: async () => [{ id: 1, asset_code: 'SYN-MOLD', status: 'IN_STOCK' }] },
}))
vi.mock('./pages/OperationsPage', () => ({
  OperationsPage: () => <div>
    {useReadOnly() ? '只读资料页' : '可修改资料页'}
    {useCanManageBusiness() && <span>管理功能</span>}
  </div>,
}))

const tablet = {
  id: 1, username: 'synthetic', read_only: true, dispatch_only: false,
  dispatch_readonly: true, can_manage_business: false,
}
const session = vi.mocked(authApi.session)
const fetch = vi.mocked(apiFetch)
function open(path: string, user = tablet) {
  session.mockResolvedValue({ authenticated: true, user })
  fetch.mockResolvedValue({ now: '2026-12-20T08:00:00+08:00', employees: [], sources: [], logs: [] })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>)
  return client
}

beforeEach(() => { vi.clearAllMocks() })

it('从首页直达现场派工，能查只读资料并一键返回，不显示管理或写入菜单', async () => {
  open('/')
  expect(await screen.findByRole('button', { name: /临时返工/ })).toBeEnabled()
  expect(screen.queryByText(/品检机|时效与良率|操作留痕/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /查资料/ }))
  expect(await screen.findByText('只读资料页')).toBeVisible()
  expect(screen.getByText(/这里仅可查看/)).toBeVisible()
  expect(screen.queryByText('管理功能')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '打开导航' }))
  expect(await screen.findByText('后道派工')).toBeVisible()
  expect(screen.getByText('订单管理')).toBeVisible()
  expect(screen.queryByText(/数据分析|货架配置|模具 Excel 导入/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '回到派工' }))
  expect(await screen.findByRole('button', { name: /临时返工/ })).toBeEnabled()
})

it('新专号直接打开模具导入仅进入只读台账', async () => {
  open('/imports')
  expect(await screen.findByText('SYN-MOLD')).toBeInTheDocument()
  expect(screen.queryByText(/新增模具|模具操作|上传并预检/)).toBeNull()
})

it('同一用户失去派工许可，立即清除派工缓存并退出派工页', async () => {
  const client = open('/dispatch')
  expect(await screen.findByRole('button', { name: /临时返工/ })).toBeEnabled()
  expect(client.getQueriesData({ queryKey: ['dispatch'] })).toHaveLength(1)
  session.mockResolvedValue({ authenticated: true, user: { ...tablet, dispatch_readonly: false } })
  await act(() => client.invalidateQueries({ queryKey: ['session'] }))
  await waitFor(() => expect(screen.queryByText(/临时返工/)).toBeNull())
  expect(client.getQueriesData({ queryKey: ['dispatch'] })).toEqual([])
})

it('即使遇到冲突的管理标志，新专号也无权查看经营分析', async () => {
  open('/analytics', { ...tablet, can_manage_business: true })
  expect(await screen.findByText('无权查看经营与绩效数据')).toBeVisible()
  expect(fetch).not.toHaveBeenCalled()
})

it('保留旧平板仅派工限制，不打开资料入口', async () => {
  open('/orders', { ...tablet, dispatch_only: true, dispatch_readonly: false, read_only: false })
  expect(await screen.findByRole('button', { name: /临时返工/ })).toBeEnabled()
  expect(screen.queryByText('查资料')).toBeNull()
})
