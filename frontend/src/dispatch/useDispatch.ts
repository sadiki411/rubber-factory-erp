import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, apiFetch } from '../api/client'
import type { Board, Command, Reply, Send } from './types'
import { employeeLabels } from './format'
import { nextShiftRefresh } from './shift'

const url = '/api/dispatch/'
const timeoutSeconds = 20
export const loginError = '登录已失效或权限不足，请重新登录'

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

function failureReason(error: unknown) {
  if (denied(error)) return loginError
  if (error instanceof ApiError) {
    if (error.status >= 500) return `服务器繁忙(${error.status})`
    return error.message
  }
  if ((error instanceof DOMException || error instanceof Error) && ['AbortError', 'TimeoutError'].includes(error.name)) {
    return `请求超时(${timeoutSeconds}秒)`
  }
  return '无法连接服务器，请检查网络'
}

async function dispatchFetch<T>({ signal, ...init }: RequestInit = {}) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal?.addEventListener('abort', abort)
  const timeout = window.setTimeout(abort, timeoutSeconds * 1000)
  try {
    return await apiFetch<T>(url, { ...init, cache: 'no-store', signal: controller.signal })
  } finally {
    clearTimeout(timeout)
    signal?.removeEventListener('abort', abort)
  }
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
    queryFn: ({ signal }) => dispatchFetch<Board>({ signal }),
    // Even when the tablet reports offline, a manual refresh must settle or time out.
    networkMode: 'always',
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
  const [retrying, setRetrying] = useState(false)
  const [retryCount, setRetryCount] = useState(0)
  const [retryError, setRetryError] = useState('')

  function confirmed() {
    setUncertain(undefined)
    setRetryCount(0)
    setRetryError('')
    void client.invalidateQueries({ queryKey: ['dispatch', 'management'] })
  }

  async function submit(request: Request, retry = false) {
    if (readOnly || sending.current) return
    sending.current = true
    setBusy(true)
    setRetrying(retry)
    if (retry) setRetryCount(count => count + 1)
    setRetryError('')
    setNotice('')
    setError('')
    try {
      const result = await dispatchFetch<Reply>({ method: 'POST', body: request.body })
      confirmed()
      const updated = await query.refetch()
      setNotice(request.message)
      onSuccess(result, request.action, updated.isError ? undefined : updated.data)
    } catch (e) {
      if (denied(e)) void client.invalidateQueries({ queryKey: ['session'] })
      if (!retry && e instanceof ApiError && e.status >= 400 && e.status < 500) {
        setError(failureReason(e))
        void query.refetch()
      } else {
        // A lost response may follow a successful write. Keep exactly the original command and UUID.
        setUncertain(request)
        setRetryError(failureReason(e))
      }
    } finally {
      sending.current = false
      setBusy(false)
      setRetrying(false)
    }
  }

  async function recover() {
    if (!uncertain || sending.current) return false
    sending.current = true
    setBusy(true)
    setRetryError('')
    try {
      const updated = await query.refetch({ throwOnError: true })
      if (!updated.isSuccess) throw updated.error
      confirmed()
      setNotice('已刷新最新状态，请核对刚才是否已派工，如未派上请重新操作')
      return true
    } catch (e) {
      setRetryError(failureReason(e))
      if (denied(e)) void client.invalidateQueries({ queryKey: ['session'] })
      return false
    } finally {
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
    query, send, busy, notice, error, uncertain, retrying, retryCount, retryError, recover,
    retry: () => uncertain && void submit(uncertain, true),
    clear: () => { setError(''); setNotice('') },
  }
}
