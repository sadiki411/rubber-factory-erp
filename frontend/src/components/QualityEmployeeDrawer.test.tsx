import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { qualityApi } from '../api/client'
import { QualityEmployeeDrawer } from './QualityFormDrawers'
import { shiftText } from './dispatchDefaults'

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((media: string) => ({
    matches: false, media, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

it('edits fixed hours, blocks an inverted shift and clears a lunch override', async () => {
  const person = {
    id: 7, name: '合成品检甲', role: 'INSPECTOR' as const, employee_no: 'SYN-A', is_active: true,
    lunch_start_time: '11:45:00',
  }
  expect(shiftText(person)).toBe('07:30–19:30 · 午休 11:45–13:00')
  const update = vi.spyOn(qualityApi, 'updateEmployee').mockResolvedValue(person)
  render(<QueryClientProvider client={new QueryClient()}><App>
    <QualityEmployeeDrawer open employee={person} onClose={vi.fn()} />
  </App></QueryClientProvider>)
  const save = screen.getByRole('button', { name: /保\s*存/ })
  const lunch = screen.getByLabelText(/午休开始/)
  expect(lunch).toHaveValue('11:45')
  fireEvent.change(lunch, { target: { value: '' } })
  fireEvent.change(screen.getByLabelText(/上班/), { target: { value: '08:00' } })
  fireEvent.change(screen.getByLabelText(/下班/), { target: { value: '07:15' } })
  fireEvent.click(save)
  expect(await screen.findByText('下班须晚于当天上班时间')).toBeInTheDocument()
  expect(update).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText(/下班/), { target: { value: '18:00' } })
  fireEvent.click(save)
  await waitFor(() => expect(update).toHaveBeenCalledWith(person.id, expect.objectContaining({
    work_start_time: '08:00', work_end_time: '18:00', lunch_start_time: null,
  })))
  expect(update.mock.calls[0][1]).not.toHaveProperty('lunch_end_time')
  update.mockRestore()
})
