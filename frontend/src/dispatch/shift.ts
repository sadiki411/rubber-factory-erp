import { beijingInput } from './format'
import type { Board, Employee } from './types'

// Compare the server's Beijing clock with today's directory hours. A resumed
// segment uses today's hours, even when the earlier segment is from another day.
export function overtimeShift(now: string, employee?: Employee) {
  const stamp = beijingInput(now)
  const end = employee?.work_end_time?.slice(0, 5) || '19:30'
  if (!employee || !stamp || stamp.slice(11, 16) < end) return
  return { end, name: employee.name, key: [stamp.slice(0, 10), employee.id, end].join('/') }
}

// A confirmation panel can stay open across a shift boundary. Bring forward
// the next board read instead of trusting a wall clock on an old tablet.
export function nextShiftRefresh(board?: Board) {
  if (!board) return 30_000
  const now = Date.parse(board.now)
  const day = beijingInput(board.now).slice(0, 10)
  let interval = 30_000
  for (const { work_end_time } of board.employees) {
    const end = work_end_time?.slice(0, 5) || '19:30'
    const remaining = Date.parse(day + 'T' + end + ':00+08:00') - now
    if (remaining > 0) interval = Math.min(interval, remaining + 100)
  }
  return interval
}
