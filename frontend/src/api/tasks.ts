import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type TaskStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
export type ReviewStatus = 'pending' | 'accepted' | 'changes_requested'

export type TaskError = { code: string; message: string }

export type Task = {
  task_id: string
  title: string
  status: TaskStatus
  stop_requested: boolean
  created_at: string
  updated_at: string
}

export type TaskUsage = {
  input_tokens: number | null
  output_tokens: number | null
  cache_read_tokens: number | null
  cache_write_tokens: number | null
  source: string | null
  cost: number | null
  currency: string | null
  cost_source: string | null
  aggregation: string
  estimated: boolean
  price_source: string | null
  price_version: string | null
}

export type TaskRun = {
  run_id: string
  status: string
  cli: string
  model: string | null
  environment: string
  started: boolean
  started_at: string | null
  finished_at: string | null
  result: string | null
  truncated: boolean
  error: TaskError | null
  usage: TaskUsage | null
  warnings: TaskEvent[]
}

export type TaskDetail = Task & {
  goal: string
  acceptance_criteria: string[]
  source_session_id: string | null
  input_template_id: string | null
  parent_task_id: string | null
  review_status: ReviewStatus
  reviewer: string | null
  reviewed_at: string | null
  review_comment: string | null
  run: TaskRun | null
}

export type TaskEvent = {
  sequence: number
  type: 'started' | 'output' | 'warning' | 'error' | 'finished'
  category: string | null
  content: string
  created_at: string
  truncated: boolean
}

export type EventsPage = {
  events: TaskEvent[]
  next_cursor: string | null
  last_cursor: string | null
}

export type TaskArtifact = {
  artifact_id: string
  run_id: string
  name: string
  type: string
  size: number
  created_at: string
  download_url: string
}

export type InputTemplate = { id: string; name: string; description: string }

export type CreateTask = {
  title?: string
  goal: string
  acceptance_criteria?: string[]
  source_session_id?: string | null
  input_template_id?: string | null
  parent_task_id?: string | null
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const TASKS = '/api/v1'

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${TASKS}${path}`, {
      ...init,
      credentials: 'include',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-Requested-With': 'SuperAgent',
        ...init.headers,
      },
    })
  } catch {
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

export const listTasks = () =>
  request<{ tasks: Task[] }>('/tasks').then((data) => {
    if (!Array.isArray(data?.tasks)) {
      throw new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message: '任务列表格式不正确', requestId: null })
    }
    return data.tasks
  })

export const createTask = (payload: CreateTask) =>
  request<{ task_id: string; status: TaskStatus; created_at: string; acceptance_missing: boolean }>(
    '/tasks',
    { method: 'POST', body: JSON.stringify(payload) },
  )

export const fetchTask = (taskId: string, signal?: AbortSignal) =>
  request<TaskDetail>(`/tasks/${encodeURIComponent(taskId)}`, { method: 'GET', signal })

export const fetchEvents = (
  taskId: string,
  cursor: string | null,
  limit = 50,
  signal?: AbortSignal,
): Promise<EventsPage> => {
  const params = new URLSearchParams({ limit: String(limit) })
  if (cursor) params.set('cursor', cursor)
  return request<EventsPage>(`/tasks/${encodeURIComponent(taskId)}/events?${params}`, {
    method: 'GET',
    signal,
  })
}

export const cancelTask = (taskId: string) =>
  request<{ task_id: string; accepted: boolean; status: TaskStatus; stop_requested: boolean }>(
    `/tasks/${encodeURIComponent(taskId)}/cancel`,
    { method: 'POST', body: '{}' },
  )

export const listTemplates = () =>
  request<{ templates: InputTemplate[] }>('/input-templates').then((data) =>
    Array.isArray(data?.templates) ? data.templates : [],
  )

export const listArtifacts = (taskId: string) =>
  request<{ artifacts: TaskArtifact[] }>(`/tasks/${encodeURIComponent(taskId)}/artifacts`).then(
    (data) => (Array.isArray(data?.artifacts) ? data.artifacts : []),
  )

export const previewArtifact = (taskId: string, artifactId: string) =>
  request<{
    artifact_id: string
    name: string
    text: string | null
    truncated: boolean
    reason: string | null
  }>(`/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/preview`)

export const reviewTask = (
  taskId: string,
  status: 'accepted' | 'changes_requested',
  comment: string | null,
) =>
  request<{
    task_id: string
    review_status: ReviewStatus
    reviewer: string | null
    reviewed_at: string | null
    review_comment: string | null
  }>(`/tasks/${encodeURIComponent(taskId)}/review`, {
    method: 'POST',
    body: JSON.stringify({ status, comment }),
  })

export const artifactUrl = (artifact: TaskArtifact) => artifact.download_url

export { ChatApiError, describeError }
