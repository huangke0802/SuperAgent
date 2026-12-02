import {
  ChatApiError,
  createSseParser,
  describeError,
  notifyAuthFailure,
  type StreamEvent,
  type StreamOutcome,
} from './chat.ts'
import type { AgentConnector, AgentModelMode, AgentSkill } from './agents.ts'

export type AgentDraftStatus = 'pending' | 'confirmed' | 'consumed' | 'cancelled' | 'expired'

export type AgentDraft = {
  draft_id: string
  name: string
  role_description: string
  persona: string
  model_mode: AgentModelMode
  execution_config_ref: string | null
  skills: AgentSkill[]
  connectors: AgentConnector[]
  status: AgentDraftStatus
  expires_at: string
  created_agent_id: string | null
}

type ResponseCode = string | number

type Envelope<T> = {
  code: ResponseCode
  message: string
  data: T
  request_id?: string
}

const CHAT = '/api/v1/chat/sessions'

function draftsPath(sessionId: string): string {
  return `${CHAT}/${encodeURIComponent(sessionId)}/agent-drafts`
}

function draftPath(sessionId: string, draftId: string): string {
  return `${draftsPath(sessionId)}/${encodeURIComponent(draftId)}`
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {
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
  const successful = body != null && (body.code === 'OK' || body.code === 0)
  if (!response.ok || !successful) {
    const code =
      typeof body?.code === 'string'
        ? body.code
        : body?.code != null
          ? String(body.code)
          : `HTTP_${response.status}`
    notifyAuthFailure(response.status, code)
    throw new ChatApiError({
      status: response.status,
      code,
      message: body?.message ?? '服务返回了无法识别的内容',
      requestId: body?.request_id ?? response.headers.get('X-Request-ID'),
    })
  }
  return body.data
}

function invalid(message: string): ChatApiError {
  return new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message, requestId: null })
}

export const listAgentDrafts = (sessionId: string, signal?: AbortSignal) =>
  request<{ drafts: AgentDraft[] }>(draftsPath(sessionId), {
    method: 'GET',
    signal,
  }).then((data) => {
    if (!Array.isArray(data?.drafts)) throw invalid('Agent 草案列表格式不正确')
    return data.drafts
  })

export const confirmAgentDraft = (sessionId: string, draftId: string) =>
  request<AgentDraft>(`${draftPath(sessionId, draftId)}/confirm`, { method: 'POST' })

export const cancelAgentDraft = (sessionId: string, draftId: string) =>
  request<AgentDraft>(`${draftPath(sessionId, draftId)}/cancel`, { method: 'POST' })

const EVENT_NAMES = new Set<string>(['accepted', 'started', 'output', 'usage', 'error', 'finished'])

/** Continue a confirmed Agent draft; success is only what the server reports. */
export async function continueAgentDraft(
  sessionId: string,
  draftId: string,
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
): Promise<StreamOutcome> {
  let response: Response
  try {
    response = await fetch(`${draftPath(sessionId, draftId)}/continue`, {
      method: 'POST',
      credentials: 'include',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        'X-Requested-With': 'SuperAgent',
      },
      body: '{}',
      signal,
    })
  } catch (error) {
    if (signal.aborted) return { kind: 'aborted' }
    if (error instanceof DOMException && error.name === 'AbortError') return { kind: 'aborted' }
    throw new ChatApiError({ status: 0, code: 'NETWORK_ERROR', message: '无法连接后端', requestId: null })
  }

  if (!response.ok) {
    let body: Envelope<unknown> | null = null
    try {
      body = (await response.json()) as Envelope<unknown>
    } catch {
      body = null
    }
    const code =
      typeof body?.code === 'string'
        ? body.code
        : body?.code != null
          ? String(body.code)
          : `HTTP_${response.status}`
    notifyAuthFailure(response.status, code)
    throw new ChatApiError({
      status: response.status,
      code,
      message: body?.message ?? '继续创建 Agent 失败',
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
    if (signal.aborted) return { kind: 'aborted' }
  } finally {
    if (signal.aborted) void reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
  return outcome
}

export { ChatApiError, describeError }
