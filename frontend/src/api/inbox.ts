import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type InboxRecord = Record<string, unknown>

export type WorkItem = InboxRecord & {
  id?: string
  work_item_id?: string
  kind?: string
  type?: string
  source_kind?: string
  status?: string
  draft_status?: string
  title?: string
  summary?: string
  description?: string
  detail?: string
  reason?: string
  priority?: string
  priority_reason?: string
  source_event_id?: string
  source_event_ids?: string[]
  source_proposal_id?: string
  proposal_id?: string
  batch_id?: string
  task_id?: string
  request_id?: string | null
  waiting_reason?: string | null
  evidence_refs?: string[]
  version?: number
  expected_version?: number
  created_at?: string | null
  updated_at?: string | null
  [key: string]: unknown
}

export type InboxEvent = InboxRecord & {
  event_id?: string
  id?: string
  external_event_id?: string
  source_instance_id?: string
  sender_id?: string
  chat_id?: string
  thread_id?: string
  text?: string
  priority?: string
  triage_reason?: string | null
  status?: string
  batch_id?: string | null
  occurred_at?: string | null
  received_at?: string | null
  truncated?: boolean
  [key: string]: unknown
}

export type BatchDetail = InboxRecord & {
  batch_id?: string
  status?: string
  active_attempt?: number
  attempt_count?: number
  event_ids?: string[]
  runs?: InboxRecord[]
  next_retry_at?: string | null
  error?: { code?: string; message?: string } | string | null
  proposals?: InboxRecord[]
  [key: string]: unknown
}

export type Proposal = InboxRecord & {
  proposal_id?: string
  batch_id?: string
  disposition?: string
  status?: string
  draft_status?: string
  title?: string
  explanation?: string
  source_events?: unknown[]
  source_event_ids?: string[]
  task_id?: string | null
  [key: string]: unknown
}

export type ProposalDetail = Proposal & {
  config_summary?: unknown
  payload?: unknown
  summary?: string | null
  task_status?: string | null
  can_confirm?: boolean
  can_cancel?: boolean
  expires_at?: string | null
  actions?: InboxRecord[]
  [key: string]: unknown
}

export type Advancement = InboxRecord & {
  advancement_id?: string
  task_id?: string
  request_id?: string | null
  question_version?: number
  version?: number
  action?: string
  reason?: string | null
  answer?: string | null
  evidence_refs?: string[]
  policy_id?: string | null
  policy_version?: string | null
  status?: string
  created_at?: string | null
  updated_at?: string | null
  [key: string]: unknown
}

export type MockEventInput = {
  fixture_id?: string
  text?: string
  external_event_id?: string
  [key: string]: unknown
}

export type MockEventResult = {
  event_id: string
  duplicate: boolean
  priority: string
  triage_reason: string | null
  status: string
  received_at: string | null
}

export type ProposalConfirmation = {
  proposal_id: string
  task_id: string
  task_status: string
  consumed_at: string | null
  reused: boolean
}

export type TodoResolution = {
  id?: string
  work_item_id?: string
  status: string
  version?: number
  expected_version?: number
  request_id?: string
  reused?: boolean
}

export type TodoResolvePayload = {
  status: 'done' | 'dismissed'
  expected_version: number
  request_id: string
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const INBOX = '/api/v1/inbox'

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${INBOX}${path}`, {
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

function invalidResponse(message: string): never {
  throw new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message, requestId: null })
}

function requireList<T>(data: { [key: string]: unknown } | null | undefined, field: string, message: string): T[] {
  const value = data?.[field]
  if (!Array.isArray(value)) invalidResponse(message)
  return value as T[]
}

function segment(value: string): string {
  return encodeURIComponent(value)
}

export const injectMockEvent = (payload: MockEventInput = {}) =>
  request<MockEventResult>('/mock-events', { method: 'POST', body: JSON.stringify(payload) })

export const listEvents = (signal?: AbortSignal) =>
  request<{ events?: unknown }>('/events', { method: 'GET', signal }).then((data) =>
    requireList<InboxEvent>(data as { events?: unknown } | null, 'events', '原消息列表格式不正确'),
  )

export const fetchBatch = (batchId: string, signal?: AbortSignal) =>
  request<BatchDetail>(`/batches/${segment(batchId)}`, { method: 'GET', signal })

export const listProposals = (signal?: AbortSignal) =>
  request<{ proposals?: unknown }>('/proposals', { method: 'GET', signal }).then((data) =>
    requireList<Proposal>(data as { proposals?: unknown } | null, 'proposals', '建议列表格式不正确'),
  )

export const fetchProposal = (proposalId: string, signal?: AbortSignal) =>
  request<ProposalDetail>(`/proposals/${segment(proposalId)}`, { method: 'GET', signal })

export const confirmProposal = (proposalId: string) =>
  request<ProposalConfirmation>(`/proposals/${segment(proposalId)}/confirm`, { method: 'POST' })

export const cancelProposal = (proposalId: string) =>
  request<ProposalDetail>(`/proposals/${segment(proposalId)}/cancel`, { method: 'POST' })

export const retryBatch = (batchId: string) =>
  request<BatchDetail>(`/batches/${segment(batchId)}/retry`, { method: 'POST' })

export const listWorkItems = (signal?: AbortSignal) =>
  request<{ work_items?: unknown }>('/work-items', { method: 'GET', signal }).then((data) =>
    requireList<WorkItem>(data as { work_items?: unknown } | null, 'work_items', '工作项列表格式不正确'),
  )

export const resolveTodo = (todoId: string, payload: TodoResolvePayload) =>
  request<TodoResolution>(`/todos/${segment(todoId)}/resolve`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const listAdvancements = (taskId: string, signal?: AbortSignal) =>
  request<{ advancements?: unknown }>(`/tasks/${segment(taskId)}/advancements`, {
    method: 'GET',
    signal,
  }).then((data) =>
    requireList<Advancement>(
      data as { advancements?: unknown } | null,
      'advancements',
      '推进历史格式不正确',
    ),
  )

export { ChatApiError, describeError }
