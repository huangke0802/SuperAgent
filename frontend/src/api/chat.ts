export type SessionStatus = 'idle' | 'running' | 'save_failed' | 'blocked'

export type MessageStatus =
  | 'pending'
  | 'streaming'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'timed_out'

export type RunStatus = 'pending' | 'running' | MessageStatus

export type ChatError = { code: string; message: string }

export type Usage = {
  input_tokens: number | null
  output_tokens: number | null
  cache_read_tokens: number | null
  cache_write_tokens: number | null
  source: string | null
  cost: number | null
  currency: string | null
  cost_source: string | null
  estimated: boolean
  price_source: string | null
  price_version: string | null
}

export type ChatSession = {
  session_id: string
  title: string
  status: SessionStatus
  updated_at: string | null
  archived_at?: string | null
  error: ChatError | null
}

export type ChatMessage = {
  message_id: string
  run_id: string
  role: 'user' | 'assistant'
  content: string
  status: MessageStatus | null
  truncated: boolean
  error: ChatError | null
  usage: Usage | null
  created_at: string | null
}

export type MessagesResponse = {
  session_id: string
  status: SessionStatus
  error: ChatError | null
  messages: ChatMessage[]
}

export type TraceEvent = {
  sequence: number
  type: string
  timestamp: string | null
  kind?: string
  stream?: string | null
  error_category?: string | null
  final_status?: string | null
  tool_id?: string
  call_tool_id?: string
  tool_name?: string
  tool_phase?: string
  input_keys?: string[]
  input_bytes?: number
  output_bytes?: number
  is_error?: boolean
  session_ref?: string
  model?: string
  duration_ms?: number
  [key: string]: unknown
}

export type RunTrace = {
  session_id: string
  run_id: string
  request_id: string | null
  runtime_run_id: string | null
  status: string
  error: ChatError | null
  timestamps: {
    created_at: string | null
    submitted_at: string | null
    started_at: string | null
    ended_at: string | null
  }
  context: {
    adapter: string | null
    environment: string | null
    model: string | null
    permission_mode: string | null
    workspace_ref: string | null
    cli_env_key: string | null
    cli_session_id: string | null
  }
  usage: Usage | null
  events: TraceEvent[]
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

export type ApiFailure = {
  status: number
  code: string
  message: string
  requestId: string | null
}

export class ChatApiError extends Error {
  readonly status: number
  readonly code: string
  readonly requestId: string | null

  constructor(failure: ApiFailure) {
    super(failure.message)
    this.name = 'ChatApiError'
    this.status = failure.status
    this.code = failure.code
    this.requestId = failure.requestId
  }
}

const CHAT = '/api/v1/chat'

export const UNAUTHORIZED_EVENT = 'superagent:unauthorized'
export const PASSWORD_CHANGE_REQUIRED_EVENT = 'superagent:password-change-required'

/** Shared auth signals for all business API modules. */
export function notifyAuthFailure(status: number, code?: string): void {
  if (typeof window === 'undefined') return
  if (status === 401) window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT))
  if (status === 403 && code === 'PASSWORD_CHANGE_REQUIRED') {
    window.dispatchEvent(new CustomEvent(PASSWORD_CHANGE_REQUIRED_EVENT))
  }
}

/** Backwards-compatible helper for callers that only know the HTTP status. */
export function notifyUnauthorized(status: number): void {
  notifyAuthFailure(status)
}

async function request<T>(path: string, init: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${CHAT}${path}`, {
      ...init,
      credentials: 'include',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-Requested-With': 'SuperAgent',
        ...init.headers,
      },
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ChatApiError({ status: 0, code: 'NETWORK_ERROR', message: '无法连接后端', requestId: null })
  }
  let body: Envelope<T> | null = null
  try {
    body = (await response.json()) as Envelope<T>
  } catch {
    body = null
  }
  if (!response.ok || !body || body.code !== 'OK') {
    notifyAuthFailure(response.status, body?.code ?? undefined)
    throw new ChatApiError({
      status: response.status,
      code: body?.code ?? `HTTP_${response.status}`,
      message: body?.message ?? '服务返回了无法识别的内容',
      requestId: body?.request_id ?? response.headers.get('X-Request-ID'),
    })
  }
  return body.data
}

// The server wraps lists in an object: `data.sessions`, never `data` itself.
// `includeArchived` is exclusive: the archived view lists only archived chats.
export async function listSessions(includeArchived = false): Promise<ChatSession[]> {
  const query = includeArchived ? '?include_archived=true' : ''
  const data = await request<{ sessions: ChatSession[] }>(`/sessions${query}`, { method: 'GET' })
  if (!Array.isArray(data?.sessions)) {
    throw new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message: '对话列表格式不正确', requestId: null })
  }
  return data.sessions
}

export const createSession = () =>
  request<Pick<ChatSession, 'session_id' | 'title' | 'status'>>('/sessions', { method: 'POST', body: '{}' })

export const renameSession = (sessionId: string, title: string) =>
  request<ChatSession>(`/sessions/${sessionId}`, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  })

export const archiveSession = (sessionId: string, archived: boolean) =>
  request<ChatSession>(`/sessions/${sessionId}/archive`, {
    method: 'POST',
    body: JSON.stringify({ archived }),
  })

export const deleteSession = (sessionId: string) =>
  request<ChatSession>(`/sessions/${sessionId}`, { method: 'DELETE' })

export const fetchMessages = (sessionId: string, signal?: AbortSignal) =>
  request<MessagesResponse>(`/sessions/${sessionId}/messages`, { method: 'GET', signal })

export const fetchTrace = (sessionId: string, runId: string, signal?: AbortSignal) =>
  request<RunTrace>(`/sessions/${sessionId}/runs/${runId}/trace`, { method: 'GET', signal })

export const requestStop = (sessionId: string) =>
  request<{ session_id: string; run_id: string | null; accepted: boolean; status: string }>(
    `/sessions/${sessionId}/stop`,
    { method: 'POST', body: '{}' },
  )

// ---------------------------------------------------------------------------
// Server-sent events
// ---------------------------------------------------------------------------

export type SseEvent = { event: string; data: string; id: string | null }

/**
 * Incremental parser for `text/event-stream`.
 *
 * Bytes arrive in arbitrary chunks: a multi-byte character, a CRLF pair or a
 * blank line may be split across chunks, and several events may arrive in one.
 * `feed` only ever sees decoded text; `finish` flushes whatever is left.
 */
export function createSseParser(onEvent: (event: SseEvent) => void) {
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let scanned = 0
  let lastId: string | null = null
  let pendingEvent: string | null = null
  let pendingId: string | null = null
  let data: string[] = []
  let comments = 0
  let events = 0

  const dispatch = () => {
    if (data.length > 0) {
      events += 1
      onEvent({
        event: pendingEvent ?? 'message',
        data: data.join('\n'),
        id: pendingId ?? lastId,
      })
    }
    pendingEvent = null
    pendingId = null
    data = []
  }

  const line = (text: string) => {
    if (text === '') {
      dispatch()
      return
    }
    if (text.startsWith(':')) {
      comments += 1
      return
    }
    const colon = text.indexOf(':')
    const field = colon === -1 ? text : text.slice(0, colon)
    let value = colon === -1 ? '' : text.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'data') data.push(value)
    else if (field === 'event') pendingEvent = value
    else if (field === 'id' && !value.includes('\u0000')) lastId = pendingId = value
  }

  const feedText = (text: string) => {
    buffer += text
    let index = scanned
    while (index < buffer.length) {
      const char = buffer[index]
      if (char === '\n') {
        line(buffer.slice(0, index))
        buffer = buffer.slice(index + 1)
        index = 0
        continue
      }
      if (char === '\r') {
        if (index === buffer.length - 1) break // maybe followed by \n in the next chunk
        line(buffer.slice(0, index))
        buffer = buffer.slice(index + (buffer[index + 1] === '\n' ? 2 : 1))
        index = 0
        continue
      }
      index += 1
    }
    // Only a trailing "\r" can have stopped the scan; everything before it is plain text.
    scanned = Math.max(0, buffer.length - 1)
  }

  return {
    feed(chunk: Uint8Array) {
      feedText(decoder.decode(chunk, { stream: true }))
    },
    finish() {
      feedText(decoder.decode())
      if (buffer.length > 0) line(buffer)
      buffer = ''
      scanned = 0
      dispatch()
    },
    get stats() {
      return { events, comments }
    },
  }
}

export type StreamEventName = 'accepted' | 'started' | 'output' | 'usage' | 'error' | 'finished'

export type StreamEvent = {
  event: StreamEventName | string
  sequence: number | null
  run_id: string | null
  request_id: string | null
  data: Record<string, unknown>
}

export type StreamOutcome =
  // The server sent `finished`: the turn is over.
  | { kind: 'finished'; status: string; saved: boolean; truncated: boolean }
  // The connection ended without `finished` (closed, network failure, timeout).
  | { kind: 'closed' }
  // We unsubscribed on purpose; the turn keeps running on the server.
  | { kind: 'aborted' }
  // The response was not an event stream at all.
  | { kind: 'invalid'; detail: string }

const EVENT_NAMES = new Set<string>(['accepted', 'started', 'output', 'usage', 'error', 'finished'])

/**
 * POST one message and read its event stream. Resolves with how the stream ended.
 * `onEvent` is called for every event in arrival order.
 */
export async function sendMessage(
  sessionId: string,
  content: string,
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
): Promise<StreamOutcome> {
  let response: Response
  try {
    response = await fetch(`${CHAT}/sessions/${sessionId}/messages`, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        'X-Requested-With': 'SuperAgent',
      },
      body: JSON.stringify({ content }),
      signal,
    })
  } catch (error) {
    if (signal.aborted) return { kind: 'aborted' }
    throw new ChatApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: '无法连接后端',
      requestId: null,
    })
  }

  if (!response.ok) {
    let body: Envelope<unknown> | null = null
    try {
      body = (await response.json()) as Envelope<unknown>
    } catch {
      body = null
    }
    notifyAuthFailure(response.status, body?.code ?? undefined)
    throw new ChatApiError({
      status: response.status,
      code: body?.code ?? `HTTP_${response.status}`,
      message: body?.message ?? '发送失败',
      requestId: body?.request_id ?? response.headers.get('X-Request-ID'),
    })
  }
  if (!response.body || !(response.headers.get('content-type') ?? '').includes('text/event-stream')) {
    return { kind: 'invalid', detail: `HTTP ${response.status}，响应不是事件流` }
  }

  let outcome: StreamOutcome = { kind: 'closed' }
  const parser = createSseParser(({ event, data }) => {
    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(data) as Record<string, unknown>
    } catch {
      outcome = { kind: 'invalid', detail: '收到无法解析的事件' }
      return
    }
    if (!EVENT_NAMES.has(event)) return
    onEvent({
      event,
      sequence: typeof payload.sequence === 'number' ? payload.sequence : null,
      run_id: typeof payload.run_id === 'string' ? payload.run_id : null,
      request_id: typeof payload.request_id === 'string' ? payload.request_id : null,
      data: (payload.data ?? {}) as Record<string, unknown>,
    })
    if (event === 'finished') {
      const finished = payload.data as { status?: string; saved?: boolean; truncated?: boolean }
      outcome = {
        kind: 'finished',
        status: finished?.status ?? 'unknown',
        saved: finished?.saved === true,
        truncated: finished?.truncated === true,
      }
    }
  })

  const reader = response.body.getReader()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      parser.feed(value)
    }
    parser.finish()
  } catch {
    // We unsubscribed, or the connection broke mid-stream. In both cases the
    // events that already arrived stand; only an explicit `finished` counts.
    if (signal.aborted) return { kind: 'aborted' }
  } finally {
    if (signal.aborted) void reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
  return outcome
}

export function describeError(error: unknown): string {
  if (error instanceof ChatApiError) {
    const id = error.requestId ? `（请求标识 ${error.requestId}）` : ''
    return `${error.message} [${error.code}]${id}`
  }
  if (error instanceof Error) return error.message
  return String(error)
}
