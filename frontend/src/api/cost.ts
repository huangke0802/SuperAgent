import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type CostCandidate = {
  candidate_id: string
  cli_id: string
  model_id: string
  enabled: boolean
  tier: string
  task_types: string[]
  priority: number
  supports_model_pin: boolean
  data_scope: string
  compatibility?: string | Record<string, unknown> | null
  actions?: string[]
  [key: string]: unknown
}

export type CostPrice = {
  price_id: string
  candidate_id: string
  currency: string
  input_price: number | null
  output_price: number | null
  cache_price: number | null
  unit: string
  effective_at: string
  version: number
  source: string
  [key: string]: unknown
}

export type CostRule = {
  task_type: string
  candidate_ids?: string[]
  strategy?: string
  enabled?: boolean
  [key: string]: unknown
}

export type CostQuota = {
  user_id: string
  period_start: string
  period_end: string
  timezone: string
  monthly_limit: number | null
  unlimited: boolean
  settled_tokens: number | null
  reserved_tokens: number | null
  overage: boolean
  [key: string]: unknown
}

export type CostReservation = {
  reservation_id: string
  run_kind: string
  platform_run_id: string
  user_id: string
  reserved_tokens: number
  status: string
  settled_tokens: number | null
  reason: string | null
  version?: number
  actions?: string[]
  [key: string]: unknown
}

export type CostUsage = {
  usage_id?: string
  user_id?: string | null
  project_id?: string | null
  agent_id?: string | null
  model?: string | null
  input_tokens?: number | null
  output_tokens?: number | null
  cache_read_tokens?: number | null
  cache_write_tokens?: number | null
  total_tokens?: number | null
  currency?: string | null
  cost?: number | null
  cost_source?: string | null
  source?: string | null
  mock?: boolean
  unknown?: boolean
  partial?: boolean
  reason?: string | null
  [key: string]: unknown
}

export type CostUsageResult = {
  usage: CostUsage[]
  known_total?: number | null
  currencies?: string[]
  unknown_count?: number
  partial?: boolean
  [key: string]: unknown
}

export type CostAuditEvent = {
  event_id: string
  actor: string
  action: string
  object_type: string
  object_id: string
  result: string
  created_at: string
  request_id: string | null
  detail?: string | Record<string, unknown> | null
  [key: string]: unknown
}

export type CreateCandidatePayload = {
  cli_id: string
  model_id: string
  tier: string
  task_types: string[]
  priority: number
  supports_model_pin: boolean
  data_scope: string
  compatibility?: string | Record<string, unknown> | null
}

export type PatchCandidatePayload = Partial<CreateCandidatePayload>

export type CreatePricePayload = {
  candidate_id: string
  currency: string
  input_price: number | null
  output_price: number | null
  cache_price: number | null
  unit: string
  effective_at: string
  source: string
}

export type PatchRulePayload = Record<string, unknown>

export type PatchQuotaPayload = {
  monthly_limit?: number | null
  unlimited?: boolean
  timezone?: string
  period_start?: string
  period_end?: string
}

export type ReconcileAction = 'settle' | 'release' | 'unknown' | 'conflict'

export type ReconcileReservationPayload = {
  action: ReconcileAction
  reason: string
  settled_tokens?: number | null
  reservation_version?: number
  request_id?: string
  [key: string]: unknown
}

export type CostUsageFilters = {
  user_id?: string
  project_id?: string
  agent_id?: string
  model?: string
  from?: string
  to?: string
}

export type CostAuditFilters = {
  action?: string
  actor?: string
  from?: string
  to?: string
}

type ResponseCode = string | number

type Envelope<T> = {
  code: ResponseCode
  message: string
  data: T
  request_id?: string
}

const API = '/api/v1/cost'
const MAX_RANGE_DAYS = 366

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
  if (!response.ok || body == null || (body.code !== 'OK' && body.code !== 0)) {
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

function invalidQuery(message: string): ChatApiError {
  return new ChatApiError({ status: 400, code: 'INVALID_QUERY', message, requestId: null })
}

function asObject(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function requireArray<T>(data: unknown, key: string, message: string): T[] {
  const record = asObject(data)
  const value = record[key]
  if (!Array.isArray(value)) throw invalid(message)
  return value as T[]
}

function requireObject<T>(data: unknown, key: string, idKey: string, message: string): T {
  const record = asObject(data)
  const value = (record[key] ?? data) as Record<string, unknown>
  if (typeof value[idKey] !== 'string' || !value[idKey]) throw invalid(message)
  return value as T
}

function buildQuery(values: Record<string, string | number | boolean | null | undefined>): string {
  const params = new URLSearchParams()
  Object.entries(values).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return
    params.set(key, String(value))
  })
  const query = params.toString()
  return query ? `?${query}` : ''
}

function checkRange(from?: string, to?: string): void {
  if (!from && !to) return
  const fromTime = from ? Date.parse(from) : null
  const toTime = to ? Date.parse(to) : null
  if ((from && fromTime === null) || (to && toTime === null)) {
    throw invalidQuery('时间范围格式不正确')
  }
  if (fromTime !== null && toTime !== null && fromTime > toTime) {
    throw invalidQuery('开始时间不能晚于结束时间')
  }
  if (
    fromTime !== null &&
    toTime !== null &&
    toTime - fromTime > MAX_RANGE_DAYS * 24 * 60 * 60 * 1000
  ) {
    throw invalidQuery(`时间范围不能超过 ${MAX_RANGE_DAYS} 天`)
  }
}

function candidatePath(candidateId: string): string {
  return `/candidates/${encodeURIComponent(candidateId)}`
}

export const listCandidates = (signal?: AbortSignal) =>
  request<{ candidates: CostCandidate[] }>('/candidates', { method: 'GET', signal }).then((data) =>
    requireArray<CostCandidate>(data, 'candidates', '候选列表格式不正确'),
  )

export const createCandidate = (payload: CreateCandidatePayload) =>
  request<{ candidate: CostCandidate }>('/candidates', {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) =>
    requireObject<CostCandidate>(data, 'candidate', 'candidate_id', '创建候选结果格式不正确'),
  )

export const patchCandidate = (candidateId: string, payload: PatchCandidatePayload) =>
  request<{ candidate: CostCandidate }>(candidatePath(candidateId), {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) =>
    requireObject<CostCandidate>(data, 'candidate', 'candidate_id', '更新候选结果格式不正确'),
  )

export const enableCandidate = (candidateId: string) =>
  request<{ candidate: CostCandidate }>(`${candidatePath(candidateId)}/enable`, {
    method: 'POST',
    body: '{}',
  }).then((data) =>
    requireObject<CostCandidate>(data, 'candidate', 'candidate_id', '启用候选结果格式不正确'),
  )

export const disableCandidate = (candidateId: string) =>
  request<{ candidate: CostCandidate }>(`${candidatePath(candidateId)}/disable`, {
    method: 'POST',
    body: '{}',
  }).then((data) =>
    requireObject<CostCandidate>(data, 'candidate', 'candidate_id', '停用候选结果格式不正确'),
  )

export const listPrices = (candidateId?: string, signal?: AbortSignal) =>
  request<{ prices: CostPrice[] }>(`/prices${buildQuery({ candidate_id: candidateId })}`, {
    method: 'GET',
    signal,
  }).then((data) => requireArray<CostPrice>(data, 'prices', '价格列表格式不正确'))

export const createPrice = (payload: CreatePricePayload) =>
  request<{ price: CostPrice }>('/prices', {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => requireObject<CostPrice>(data, 'price', 'price_id', '价格保存结果格式不正确'))

export const listRules = (signal?: AbortSignal) =>
  request<{ rules: CostRule[] }>('/rules', { method: 'GET', signal }).then((data) =>
    requireArray<CostRule>(data, 'rules', '规则列表格式不正确'),
  )

export const patchRule = (taskType: string, payload: PatchRulePayload) =>
  request<{ rule: CostRule }>(`/rules/${encodeURIComponent(taskType)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) =>
    requireObject<CostRule>(data, 'rule', 'task_type', '规则保存结果格式不正确'),
  )

export const listQuotas = (signal?: AbortSignal) =>
  request<{ quotas: CostQuota[] }>('/quotas', { method: 'GET', signal }).then((data) =>
    requireArray<CostQuota>(data, 'quotas', '配额列表格式不正确'),
  )

export const patchQuota = (userId: string, payload: PatchQuotaPayload) =>
  request<{ quota: CostQuota }>(`/quotas/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) => requireObject<CostQuota>(data, 'quota', 'user_id', '配额保存结果格式不正确'))

export const fetchMyQuota = (signal?: AbortSignal) =>
  request<{ quota: CostQuota }>('/quotas/me', { method: 'GET', signal }).then((data) =>
    requireObject<CostQuota>(data, 'quota', 'user_id', '我的配额格式不正确'),
  )

export const listReservations = (signal?: AbortSignal) =>
  request<{ reservations: CostReservation[] }>('/reservations', { method: 'GET', signal }).then(
    (data) => requireArray<CostReservation>(data, 'reservations', '预留列表格式不正确'),
  )

export const reconcileReservation = (
  reservationId: string,
  payload: ReconcileReservationPayload,
) =>
  request<{ reservation: CostReservation }>(
    `/reservations/${encodeURIComponent(reservationId)}/reconcile`,
    { method: 'POST', body: JSON.stringify(payload) },
  ).then((data) =>
    requireObject<CostReservation>(
      data,
      'reservation',
      'reservation_id',
      '核对结果格式不正确',
    ),
  )

export const fetchUsage = (filters: CostUsageFilters = {}, signal?: AbortSignal) => {
  checkRange(filters.from, filters.to)
  return request<CostUsageResult>(`/usage${buildQuery(filters)}`, { method: 'GET', signal }).then(
    (data) => {
      if (!data || !Array.isArray(data.usage)) throw invalid('用量结果格式不正确')
      return data
    },
  )
}

export const fetchAudit = (filters: CostAuditFilters = {}, signal?: AbortSignal) => {
  checkRange(filters.from, filters.to)
  return request<{ events: CostAuditEvent[] }>(`/audit${buildQuery(filters)}`, {
    method: 'GET',
    signal,
  }).then((data) => requireArray<CostAuditEvent>(data, 'events', '审计列表格式不正确'))
}

export { ChatApiError, describeError }
