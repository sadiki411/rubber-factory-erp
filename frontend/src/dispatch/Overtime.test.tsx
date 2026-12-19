import { fireEvent, render, screen, within } from '@testing-library/react'
import { Resume, Start } from './Actions'
import { Records } from './Records'
import { nextShiftRefresh, overtimeShift } from './shift'
import type { Board, Source, WorkLog } from './types'

const source: Source = {
  key: 'order:8', group: 'LIVE', queue: true, stage: 'MANUAL', version: 0,
  customer: 'C', product_id: 6, run_id: null, order_id: 8, return_id: null, piece_return_id: null,
  order_no: 'TEST-08', item_no: '1', return_no: '', specification: '合成垫片', material: '测试料',
  photo: '', whole_mold: 'UNKNOWN', mode: 'UNSET', completed_at: null, molds: null, pieces: null,
}
const log: WorkLog = {
  id: 12, version: 3, source, status: 'PAUSED', process: 'CHECK', temporary: false,
  employee_id: 1, employee_name: '甲工', started_at: '2026-12-19T08:30:00Z', ended_at: '2026-12-19T10:00:00Z',
  notes: '', effective_seconds: 5400, auto_paused: true, overtime: false,
}
const board: Board = {
  now: '2026-12-19T10:00:00Z', sources: [source], logs: [log],
  employees: [{ id: 1, name: '甲工', work_end_time: '18:00' }, { id: 2, name: '乙工' }],
}
const checkbox = () => screen.getByRole('checkbox', { name: '本次按加班计时' })

it('按服务器北京时间识别个人下班点，白班缺省 19:30，临近下班提前刷新', () => {
  expect(overtimeShift(board.now, board.employees[0])?.end).toBe('18:00')
  expect(overtimeShift('2026-12-19T11:29:59Z', board.employees[1])).toBeUndefined()
  expect(overtimeShift('2026-12-19T11:30:00Z', board.employees[1])?.end).toBe('19:30')
  expect(nextShiftRefresh({ ...board, now: '2026-12-19T17:59:56+08:00' })).toBe(4100)
  expect(nextShiftRefresh(board)).toBe(30000)
})

it('到点拦住重复开始，换人不继承勾选，确认后发起一次加班计时', () => {
  const send = vi.fn()
  render(<Start board={{ ...board, now: '2026-12-19T19:31:00+08:00' }} active={[]} selected={1}
    panel={{ kind: 'start', source }} send={send} />)
  const start = () => screen.getByRole('button', { name: /开始初检/ })
  expect(screen.getByRole('alert')).toHaveTextContent('甲工下班时间（18:00）')
  expect(start()).toBeDisabled()
  fireEvent.click(start())
  fireEvent.click(start())
  expect(send).not.toHaveBeenCalled()
  fireEvent.click(checkbox())
  expect(start()).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: /换人/ }))
  fireEvent.click(screen.getByRole('button', { name: /乙工/ }))
  expect(checkbox()).not.toBeChecked()
  expect(start()).toBeDisabled()
  fireEvent.click(checkbox())
  fireEvent.click(start())
  expect(send).toHaveBeenCalledTimes(1)
  expect(send.mock.calls[0][0]).toMatchObject({ action: 'start', employee_id: 2, overtime: true })
})

it.each(['PAUSED', 'DONE'] as const)('下班后 %s 记录继续或重开必须逐次确认加班', status => {
  const item = { ...log, status }
  const open = vi.fn(), send = vi.fn()
  const title = status === 'PAUSED' ? /继续/ : /重新打开/
  const { rerender } = render(<Records board={board} logs={[item]} open={open} send={send} readOnly={false} manager={false} />)
  fireEvent.click(screen.getByRole('button', { name: title }))
  expect(open).toHaveBeenCalledWith({ kind: 'resume', log: item })
  expect(send).not.toHaveBeenCalled()
  rerender(<Resume log={item} board={board} send={send} />)
  const submit = screen.getByRole('button', { name: title })
  expect(submit).toBeDisabled()
  fireEvent.click(checkbox())
  fireEvent.click(submit)
  expect(send.mock.calls[0][0]).toEqual({ action: status === 'PAUSED' ? 'resume' : 'reopen',
    log_id: item.id, version: item.version, overtime: true })
})

it('班内人工和夜间品检机仍可一键继续', () => {
  const open = vi.fn(), send = vi.fn()
  const early = { ...log, employee_id: 2, employee_name: '乙工' }
  const machine: WorkLog = { ...log, id: 22, employee_id: null, employee_name: '品检机', process: 'MACHINE' }
  render(<Records board={board} logs={[early, machine]} open={open} send={send} readOnly={false} manager />)
  for (const article of screen.getAllByRole('article')) {
    fireEvent.click(within(article).getByRole('button', { name: /继续/ }))
  }
  expect(open).not.toHaveBeenCalled()
  expect(send).toHaveBeenCalledTimes(2)
  expect(send.mock.calls.map(([cmd]) => cmd.log_id)).toEqual([early.id, machine.id])
})
