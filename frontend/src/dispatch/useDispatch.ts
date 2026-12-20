import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, apiFetch } from '../api/client'
import type { Board, Command, Reply, Send } from './types'
import { employeeLabels } from './format'
import { nextShiftRefresh } from './shift'

const url = '/api/dispatch/'

function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  return Array.from(bytes, (b, i) => ([4, 6, 8, 10].includes(i) ? '-' : '') + b.toString(16).padStart(2, '0')).join('')
}

export function denied(error: unknown) {
  return error instanceof ApiError && [401, 403].includes(error.status)
}

interface Request {
  body: string
  message: string
  action: Command['action']
}

export function useDispatch(manager: boolean, readOnly: boolean, onSuccess: (result: Reply, action: Command['action'], board?: Board) => void) {
  const client = useQueryClient()
  const query = useQuery({
    queryKey: ['dispatch', 'board', manager, readOnly],
    queryFn: ({ signal }) => apiFetch<Board>(url, { signal }),
    select: employeeLabels,
    refetchOnWindowFocus: true,
    refetchInterval: current => current.state.error ? 30_000 : nextShiftRefresh(current.state.data),
    retry: false,
  })
  const sending = useRef(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [uncertain, setUncertain] = useState<Request>()

  async function submit(request: Request) {
    if (readOnly || sending.current || denied(query.error)) return
    sending.current = true
    setBusy(true)
    setNotice('')
    setError('')
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 20000)
    try {
      const result = await apiFetch<Reply>(url, { method: 'POST', body: request.body, signal: controller.signal })
      setUncertain(undefined)
      void client.invalidateQueries({ queryKey: ['dispatch', 'management'] })
      const updated = await query.refetch()
      setNotice(request.message)
      onSuccess(result, request.action, updated.isError ? undefined : updated.data)
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) {
        setUncertain(undefined)
        setError(e.message)
        if (denied(e)) void client.invalidateQueries({ queryKey: ['session'] })
        void query.refetch()
      } else {
        // A lost response may follow a successful write. Keep exactly the original command and UUID.
        setUncertain(request)
      }
    } finally {
      clearTimeout(timeout)
      sending.current = false
      setBusy(false)
    }
  }

  const send: Send = (command: Command, message) => {
    if (!uncertain && !sending.current) {
      void submit({ body: JSON.stringify({ ...command, request_id: requestId() }), message, action: command.action })
    }
  }

  return {
    query, send, busy, notice, error, uncertain,
    retry: () => uncertain && void submit(uncertain),
    clear: () => { setError(''); setNotice('') },
  }
}
