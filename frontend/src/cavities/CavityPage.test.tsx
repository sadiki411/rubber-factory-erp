import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import CavityPage from './CavityPage'
import { CavityDrawing } from './CavityDrawing'
import { activePoints, cavityApi, findCell, geometry, initialLayout, matchesFace, presetLayout, presets, reverseCode, reverseExceptions, spotLabel, viewTransform, zoneAt, type Diagram, type Point, type Spot } from './layout'
import { LayoutEditor } from './LayoutEditor'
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
  expect(paired.cells[10].label).toBe('第1大行-里 · 1号')
  expect(paired.rows[1].y - paired.rows[2].y).toBeGreaterThan(paired.rows[0].y - paired.rows[1].y)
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
  fireEvent.click(screen.getByText(/左右镜像/))
  expect(cell.getAttribute('transform')).not.toEqual(pos)
  expect(screen.getByText('右').getAttribute('x')).toBe(left)
  expect(cell).toHaveTextContent('×')
  fireEvent.click(cell)
  expect(pick).toHaveBeenCalledWith(expect.objectContaining({ code: 'R1-C1' }))
})

const spot: Spot = { id: 'p', x: 0, y: -1, zone: '外圈', note: '试' }

it('keeps physical coordinates of old double rows and their exceptions when renumbering', () => {
  const old = { ...initialLayout, kind: 'double' as const, rows: 6, columns: 13, row_order: undefined, hidden: ['R3-C1'], overrides: { 5: 12 } }
  const legacy = geometry(old)
  expect(legacy.cells[0]).toMatchObject({ y: 131, label: '第1大行-上 · 1号' })
  const reversed = geometry(reverseExceptions({ ...old, row_order: 'bottom-up' }, 12))
  expect(reversed.radius).toEqual(19)
  expect(reversed.cells[0]).toMatchObject({ label: '第1大行-外 · 1号', number: 1 })
  for (const c of legacy.cells) {
    const mapped = reversed.cells.find(n => n.code === reverseCode(c.code, 12))!
    expect([mapped.x, mapped.y, !!mapped.number]).toEqual([c.x, c.y, !!c.number])
  }
})

it('uses large O-ring presets for new drawings only', () => {
  expect(presets.map(n => geometry(presetLayout(n)).radius)).toEqual([92, 62, 46, 36, 29])
  const save = vi.fn()
  const { container } = wrap(<LayoutEditor data={{ ...data, layout: null, points: [], default_cavities: 4 }} save={save} cancel={vi.fn()} busy={false}/>)
  expect(container.querySelectorAll('[data-code]')).toHaveLength(4)
  fireEvent.click(screen.getByLabelText('9孔 (3×3)'))
  fireEvent.click(screen.getByText('保存穴位图'))
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ layout: expect.objectContaining({ rows: 3, columns: 3, hinge: '后', row_order: 'bottom-up', shape: 'ring' }) }))
})

it('reflects both absolute and normalized coordinates about the hinge, never the face filter', () => {
  for (const hinge of ['', '后', '前', '左', '右']) {
    const upper = viewTransform({ ...initialLayout, hinge }, 'upper')
    const vertical = !['左', '右'].includes(hinge)
    expect([upper.x(10, 30), upper.y(30, 40)]).toEqual(vertical ? [10, 10] : [20, 30])
    expect(spotLabel(spot, upper)).toBe(vertical ? '6点 · 外圈' : '12点 · 外圈')
    expect(spotLabel({ ...spot, x: 1, y: 0 }, upper)).toBe(vertical ? '3点 · 外圈' : '9点 · 外圈')
    expect(upper.y(upper.y(-.7))).toBe(-.7)
  }
  expect([.65, .66, .88, .89].map(x => zoneAt(x, 0))).toEqual(['内圈', '中径', '中径', '外圈'])
  const { container } = wrap(<CavityDrawing asset="CAD-X" layout={presetLayout(4)} points={[{ ...red, face: '下模', spots: [spot] }]}/>)
  const marker = container.querySelector('[data-spot]')!
  expect(marker.getAttribute('cy')).toBe('-62')
  fireEvent.click(screen.getByText('上模掀开视图'))
  expect(marker.getAttribute('cy')).toBe('62')
  expect(container.querySelector('[data-code="R1-C2"] title')).toHaveTextContent('待修 下模')
  expect(screen.getByText('活页孔侧（与下模相连）')).toBeVisible()
})

it('saves only the changed locations on existing repairs and defaults new reports to lower', async () => {
  vi.spyOn(cavityApi, 'read').mockResolvedValue({ ...data, layout: presetLayout(4), points: [{ ...red, spots: [spot] }] })
  vi.spyOn(cavityApi, 'history').mockResolvedValue({ events: [] })
  const save = vi.spyOn(cavityApi, 'save').mockResolvedValue({ ...data, revision: 3 })
  wrap(<MemoryRouter initialEntries={['/molds/12/cavities']}><Routes><Route path="/molds/:id/cavities" element={<CavityPage/>}/></Routes></MemoryRouter>)
  fireEvent.click(await screen.findByLabelText(/1排 · 1号 R1-C1/))
  expect(screen.getByText('下模')).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getByLabelText(/1排 · 2号 R1-C2/))
  fireEvent.click(screen.getByText('放大标注孔内位置'))
  fireEvent.click(await screen.findByLabelText('删除位置 1'))
  fireEvent.click(screen.getByText('保存孔内位置'))
  await waitFor(() => expect(save).toHaveBeenCalledWith(12, { revision: 2, action: 'EDIT', codes: ['R1-C2'], spots: [] }))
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
  fireEvent.click(screen.getByText('放大查看孔内位置'))
  expect(await screen.findByLabelText('O 型圈定位图')).toBeInTheDocument()
  expect(screen.queryByText('保存孔内位置')).toBeNull()
  expect(screen.queryByText(/编辑穴位布局|已修好 \/ 完成|删除误报|连点多选/)).toBeNull()
})
