import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type AutomationType = 'once' | 'recurring'
export type AutomationRunResult = 'created' | 'skipped'

export type Automation = {
  automation_id: string
  name: string
  goal: string
  acceptance_criteria: string[]
  input_template_id: string | null
  revision: number
  type: AutomationType
  timezone: string
  run_at: string | null
  cron: string | null
  enabled: boolean
  next_run_at: string | null
  overlap_policy: 'skip'
  created_at: string
  updated_at: string
}

export type AutomationRun = {
  run_id: string
  automation_id: string
  scheduled_at: string
  fired_at: string
  result: AutomationRunResult
  task_id: string | null
  blocking_run_id: string | null
  reason: string | null
  revision: number
  goal: string
  acceptance_criteria: string[]
  input_template_id: string | null
  overlap_resolved_at: string | null
  resolved_by: string | null
  resolution_note: string | null
  task_status: string | null
}

export type PreviewPoint = { utc: string; local: string }

export type AutomationDetail = Automation & {
  upcoming: PreviewPoint[]
  recent_runs: AutomationRun[]
}

export type InputTemplate = { id: string; name: string; description: string }

export type AutomationPayload = {
  name: string
  goal: string
  acceptance_criteria: string[] | string | null
  input_template_id: string | null
  type: AutomationType
  timezone: string
  run_at?: string | null
  cron?: string | null
}

export type AutomationPreviewRequest = {
  type: AutomationType
  timezone: string
  run_at?: string | null
  cron?: string | null
}

export type AutomationPreview = { timezone: string; upcoming: PreviewPoint[] }

export type AutomationRunsPage = { runs: AutomationRun[]; next_cursor: string | null }

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const API = '/api/v1'

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API}${path}`, {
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

function expectList<T>(value: unknown, message: string): T[] {
  if (!Array.isArray(value)) {
    throw new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message, requestId: null })
  }
  return value as T[]
}

function payloadBody(payload: AutomationPayload) {
  return {
    name: payload.name,
    goal: payload.goal,
    acceptance_criteria: payload.acceptance_criteria,
    input_template_id: payload.input_template_id,
    type: payload.type,
    timezone: payload.timezone,
    run_at: payload.run_at ?? null,
    cron: payload.cron ?? null,
  }
}

function previewBody(payload: AutomationPreviewRequest) {
  return {
    type: payload.type,
    timezone: payload.timezone,
    run_at: payload.run_at ?? null,
    cron: payload.cron ?? null,
  }
}

export const listAutomations = (signal?: AbortSignal) =>
  request<{ automations: Automation[] }>('/automations', { method: 'GET', signal }).then((data) =>
    expectList<Automation>(data?.automations, '自动化列表格式不正确'),
  )

export const createAutomation = (payload: AutomationPayload) =>
  request<Automation>('/automations', { method: 'POST', body: JSON.stringify(payloadBody(payload)) })

export const fetchAutomation = (automationId: string, signal?: AbortSignal) =>
  request<AutomationDetail>(`/automations/${encodeURIComponent(automationId)}`, { method: 'GET', signal }).then((data) => {
    if (!data || typeof data !== 'object') {
      throw new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message: '自动化详情格式不正确', requestId: null })
    }
    expectList<PreviewPoint>(data.upcoming, '自动化预览格式不正确')
    expectList<AutomationRun>(data.recent_runs, '触发历史格式不正确')
    return data
  })

export const updateAutomation = (automationId: string, payload: AutomationPayload) =>
  request<Automation>(`/automations/${encodeURIComponent(automationId)}`, {
    method: 'PUT',
    body: JSON.stringify(payloadBody(payload)),
  })

export const enableAutomation = (automationId: string) =>
  request<Automation>(`/automations/${encodeURIComponent(automationId)}/enable`, { method: 'POST', body: '{}' })

export const disableAutomation = (automationId: string) =>
  request<Automation>(`/automations/${encodeURIComponent(automationId)}/disable`, { method: 'POST', body: '{}' })

export const previewAutomation = (payload: AutomationPreviewRequest) =>
  request<AutomationPreview>('/automations/preview', {
    method: 'POST',
    body: JSON.stringify(previewBody(payload)),
  }).then((data) => ({
    timezone: data?.timezone,
    upcoming: expectList<PreviewPoint>(data?.upcoming, '时间预览格式不正确'),
  }))

export const listAutomationRuns = (
  automationId: string,
  cursor: string | null,
  limit = 20,
  signal?: AbortSignal,
): Promise<AutomationRunsPage> => {
  const params = new URLSearchParams({ limit: String(limit) })
  if (cursor) params.set('cursor', cursor)
  return request<AutomationRunsPage>(`/automations/${encodeURIComponent(automationId)}/runs?${params}`, {
    method: 'GET',
    signal,
  }).then((data) => ({
    runs: expectList<AutomationRun>(data?.runs, '触发历史格式不正确'),
    next_cursor: typeof data?.next_cursor === 'string' ? data.next_cursor : null,
  }))
}

export const listAutomationTemplates = () =>
  request<{ templates: InputTemplate[] }>('/input-templates', { method: 'GET' }).then((data) =>
    expectList<InputTemplate>(data?.templates, '输入模板列表格式不正确'),
  )

export const resolveAutomationOverlap = (
  automationId: string,
  runId: string,
  resolutionNote: string,
) =>
  request<AutomationRun>(
    `/automations/${encodeURIComponent(automationId)}/runs/${encodeURIComponent(runId)}/resolve-overlap`,
    {
      method: 'POST',
      body: JSON.stringify({ confirmed_stopped: true, resolution_note: resolutionNote }),
    },
  )

export { ChatApiError, describeError }
