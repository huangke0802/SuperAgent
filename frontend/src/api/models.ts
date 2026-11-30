import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type ModelPreset = {
  key: string
  label: string
  cli_program: string
  models_url: string
  base_url: string
  env_template: string
  supports_runtime: boolean
}

export type ModelSource = {
  id: string
  name: string
  preset: string
  cli_label: string
  base_url: string
  models_url: string
  api_key_masked: string
  api_key_configured: boolean
  enabled: boolean
  selected_model_id: string | null
  model_count: number
  last_fetched_at: string | null
  last_error: string | null
  status: string
  created_at: string
  updated_at: string
}

export type ModelItem = {
  id: string
  name: string
  description: string | null
  context_length: number | null
  supports_reasoning: boolean
  available: boolean
  checked_at: string | null
}

export type CreateSourcePayload = {
  preset: string
  name: string
  base_url: string
  models_url: string
  api_key: string
  enabled: boolean
}

export type UpdateSourcePayload = {
  name?: string
  base_url?: string
  models_url?: string
  api_key?: string
  enabled?: boolean
  selected_model_id?: string | null
}

export type SourceModels = { source: ModelSource; models: ModelItem[] }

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

function updateBody(payload: UpdateSourcePayload): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (payload.name !== undefined) body.name = payload.name
  if (payload.base_url !== undefined) body.base_url = payload.base_url
  if (payload.models_url !== undefined) body.models_url = payload.models_url
  if (payload.api_key) body.api_key = payload.api_key
  if (payload.enabled !== undefined) body.enabled = payload.enabled
  if (payload.selected_model_id !== undefined) body.selected_model_id = payload.selected_model_id
  return body
}

export const listPresets = (signal?: AbortSignal) =>
  request<{ presets: ModelPreset[] }>('/models/presets', { method: 'GET', signal }).then((data) =>
    expectList<ModelPreset>(data?.presets, '预设列表格式不正确'),
  )

export const listSources = (signal?: AbortSignal) =>
  request<{ sources: ModelSource[] }>('/models/sources', { method: 'GET', signal }).then((data) =>
    expectList<ModelSource>(data?.sources, '模型配置列表格式不正确'),
  )

export const createSource = (payload: CreateSourcePayload) =>
  request<SourceModels>('/models/sources', {
    method: 'POST',
    body: JSON.stringify({
      preset: payload.preset,
      name: payload.name,
      base_url: payload.base_url,
      models_url: payload.models_url,
      api_key: payload.api_key,
      enabled: payload.enabled,
    }),
  })

export const updateSource = (sourceId: string, payload: UpdateSourcePayload) =>
  request<SourceModels>(`/models/sources/${encodeURIComponent(sourceId)}`, {
    method: 'PATCH',
    body: JSON.stringify(updateBody(payload)),
  })

export const deleteSource = (sourceId: string) =>
  request<Record<string, never>>(`/models/sources/${encodeURIComponent(sourceId)}`, {
    method: 'DELETE',
  })

export const refreshSource = (sourceId: string) =>
  request<SourceModels>(`/models/sources/${encodeURIComponent(sourceId)}/refresh`, {
    method: 'POST',
  })

export const listModels = (sourceId: string, signal?: AbortSignal) =>
  request<{ models: ModelItem[] }>(`/models/sources/${encodeURIComponent(sourceId)}/models`, {
    method: 'GET',
    signal,
  }).then((data) => expectList<ModelItem>(data?.models, '模型列表格式不正确'))

export { ChatApiError, describeError }
