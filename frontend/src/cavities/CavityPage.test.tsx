import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import CavityPage from './CavityPage'
import { CavityDrawing } from './CavityDrawing'
import { activePoints, cavityApi, findCell, geometry, initialLayout, matchesFace, type Diagram, type Point } from './layout'
import { useMountCheck } from './useMountCheck'

Object.defineProperty(window, 'matchMedia', { writable: true, value: vi.fn().mockImplementation(() => ({
  matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(),
})) })
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

const red: Point = { code: 'R1-C2', face: '都有', defect: '崩口', note: '左侧', repairs: 2, method: '', status: 'OPEN_REPAIR' }
const dead: Point = { ...red, code: 'R1-C1', status: 'DEAD_CAVITY' }
const data: Diagram = { asset_code: 'CAD-X', mold_id: 12, default_cavities: 80, revision: 2, writable: true, admin: false,
  layout: initialLayout, points: [red, dead], repair_confirmation: 'sample' }

function wrap(child: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}><App>{child}</App></QueryClientProvider>)
}
function Check() {
  const { notice, blocked, confirmation } = useMountCheck(12)
  return <>{notice}<button disabled={blocked}>{confirmation.repair_confirmation || '上机'}</button></>
}
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('numbers physical rows, keeps half pitches and separates paired groups', () => {
  expect(geometry(initialLayout).total).toBe(80)
  const staggered = geometry({ ...initialLayout, kind: 'offset', rows: 10 })
  expect(staggered.total).toBe(95)
  expect(staggered.cells[10].x - staggered.cells[0].x).toBe(27)
  const paired = geometry({ ...initialLayout, kind: 'double', rows: 2 })
  expect(paired.total).toBe(40)
  expect(paired.cells[10].label).toBe('第1大行-下 · 1号')
  expect(paired.rows[2].y - paired.rows[1].y).toBeGreaterThan(paired.rows[1].y)
  const mixed = geometry({ ...initialLayout, kind: 'double-offset', rows: 2, hidden: ['R1-C1'], overrides: { 3: 7 } })
  expect(mixed.total).toBe(34)
  expect(findCell(mixed.cells, '1')?.code).toBe('R1-C2')
  expect(findCell(mixed.cells, 'r2-c1')?.number).toBe(10)
  expect(findCell(mixed.cells, 'R1-C1')).toBeUndefined()
  expect(activePoints(data).effective).toBe(79)
  expect(matchesFace(red, '上模')).toBe(true)
  expect(matchesFace({ ...red, face: '下模' }, '上模')).toBe(false)
})

it('mirrors the coordinates with the orientation and keeps dead holes in filtered view', () => {
  const pick = vi.fn()
  const { container } = wrap(<CavityDrawing asset="CAD-X" layout={{ ...initialLayout, hinge: '左', stamp: '左前' }}
    points={[red, dead]} face="上模" onPick={pick}/>)
  const cell = container.querySelector('[data-code="R1-C1"]')!
  const pos = cell.getAttribute('transform')
  const left = screen.getByText('左').getAttribute('x')
  fireEvent.click(screen.getByText(/水平镜像/))
  expect(cell.getAttribute('transform')).not.toEqual(pos)
  expect(screen.getByText('右').getAttribute('x')).toBe(left)
  expect(cell).toHaveTextContent('×')
  fireEvent.click(cell)
  expect(pick).toHaveBeenCalledWith(expect.objectContaining({ code: 'R1-C1' }))
})

it('requires both explicit confirmations and supports inspecting CAD before mounting', async () => {
  vi.spyOn(cavityApi, 'read').mockResolvedValue(data)
  wrap(<Check/>)
  await waitFor(() => expect(screen.getByText(/尚有 1 孔待修/)).toBeVisible())
  expect(screen.getByText(/2号 · R1-C2/)).toHaveTextContent('崩口')
  expect(screen.getByText('上机')).toBeDisabled()
  fireEvent.click(screen.getByText(/展开 CAD/))
  expect(await screen.findByLabelText('CAD-X 穴位图')).toBeInTheDocument()
  fireEvent.click(screen.getByText('紧急带病上模'))
  expect(screen.getByText('上机')).toBeDisabled()
  fireEvent.click(screen.getByText('确认带病上模并留痕'))
  expect(await screen.findByText('sample')).toBeEnabled()
})

it('permits mounting with dead holes alone and displays the effective count', async () => {
  vi.spyOn(cavityApi, 'read').mockResolvedValue({ ...data, points: [dead], repair_confirmation: undefined })
  wrap(<Check/>)
  expect(await screen.findByText(/参考有效孔数 79/)).toBeInTheDocument()
  expect(screen.getByText('上机')).toBeEnabled()
  expect(screen.queryByText('紧急带病上模')).toBeNull()
})

it('allows a read-only user to inspect point history without write buttons', async () => {
  vi.spyOn(cavityApi, 'read').mockResolvedValue({ ...data, writable: false })
  const history = vi.spyOn(cavityApi, 'history').mockResolvedValue({ events: [] })
  wrap(<MemoryRouter initialEntries={['/molds/12/cavities']}><Routes><Route path="/molds/:id/cavities" element={<CavityPage/>}/></Routes></MemoryRouter>)
  fireEvent.click(await screen.findByLabelText(/1排 · 2号 R1-C2/))
  await waitFor(() => expect(history).toHaveBeenCalledWith(12, 'R1-C2'))
  expect(screen.queryByText(/编辑穴位布局|已修好 \/ 完成|删除误报|连点多选/)).toBeNull()
})
