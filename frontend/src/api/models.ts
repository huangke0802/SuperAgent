import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type CliEngine = {
  key: string
  label: string
  program: string
  install_command: string
  version_command: string
  installed: boolean
  version: string | null
  status: string
  config_dir: string | null
  config_home_env: string | null
  supports_resume: boolean
}

export type Model = {
  id?: string
  call_name: string
  call_id: string
  display_name: string
  context_size: number | null
  capabilities: string[]
  available: boolean
  checked_at: string | null
}

export type Provider = {
  id: string
  name: string
  kind: string
  vendor: string
  protocol: string
  base_url: string
  models_url: string | null
  api_key_masked: string
  api_key_configured: boolean
  model_source: string
  status: string
  last_checked_at: string | null
  last_error: string | null
  created_at: string
  updated_at: string
}

export type Binding = {
  id: string
  cli_key: string
  provider_id: string
  provider_name: string
  priority: number
  enabled: boolean
  default_model_id: string | null
  status: string
  models: Model[]
}

export type Selection = {
  cli_key: string
  cli_label: string
  provider_id: string
  provider_name: string
  binding_id: string
  default_model_id: string | null
  /** Present when the backend reports the resolved selection directly. */
  model_ref?: string | null
  models: Model[]
}

export type CreateProviderPayload = {
  name: string
  kind: string
  vendor: string
  protocol: string
  base_url: string
  models_url?: string | null
  api_key: string
  model_source?: string
}

export type UpdateProviderPayload = {
  name?: string
  base_url?: string
  models_url?: string | null
  api_key?: string
  model_source?: string
  protocol?: string
}

export type CreateBindingPayload = {
  cli_key: string
  provider_id: string
  priority?: number
  enabled?: boolean
}

export type UpdateBindingPayload = {
  priority?: number
  enabled?: boolean
  default_model_id?: string | null
}

export type SelectionRef = {
  cli_key: string
  binding_id: string
  model_ref: string
  session_id?: string | null
}

export type ProviderModels = { provider: Provider; models: Model[] }
export type EngineResult = { engine: CliEngine }
export type BindingResult = { binding: Binding }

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

function providerBody(payload: CreateProviderPayload): Record<string, unknown> {
  return {
    name: payload.name,
    kind: payload.kind,
    vendor: payload.vendor,
    protocol: payload.protocol,
    base_url: payload.base_url,
    models_url: payload.models_url ?? null,
    api_key: payload.api_key,
    model_source: payload.model_source ?? 'auto',
  }
}

function updateProviderBody(payload: UpdateProviderPayload): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (payload.name !== undefined) body.name = payload.name
  if (payload.base_url !== undefined) body.base_url = payload.base_url
  if (payload.models_url !== undefined) body.models_url = payload.models_url
  if (payload.api_key) body.api_key = payload.api_key
  if (payload.model_source !== undefined) body.model_source = payload.model_source
  if (payload.protocol !== undefined) body.protocol = payload.protocol
  return body
}

function bindingBody(payload: CreateBindingPayload): Record<string, unknown> {
  const body: Record<string, unknown> = {
    cli_key: payload.cli_key,
    provider_id: payload.provider_id,
  }
  if (payload.priority !== undefined) body.priority = payload.priority
  if (payload.enabled !== undefined) body.enabled = payload.enabled
  return body
}

function updateBindingBody(payload: UpdateBindingPayload): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (payload.priority !== undefined) body.priority = payload.priority
  if (payload.enabled !== undefined) body.enabled = payload.enabled
  if (payload.default_model_id !== undefined) body.default_model_id = payload.default_model_id
  return body
}

export const listCliEngines = (signal?: AbortSignal) =>
  request<{ engines: CliEngine[] }>('/models/cli-engines', { method: 'GET', signal }).then((data) =>
    expectList<CliEngine>(data?.engines, 'CLI 引擎列表格式不正确'),
  )

export const checkCliEngine = (key: string) =>
  request<EngineResult>(`/models/cli-engines/${encodeURIComponent(key)}/check`, {
    method: 'POST',
  }).then((data) => data.engine)

export const listProviders = (signal?: AbortSignal) =>
  request<{ providers: Provider[] }>('/models/providers', { method: 'GET', signal }).then((data) =>
    expectList<Provider>(data?.providers, '模型服务列表格式不正确'),
  )

export const createProvider = (payload: CreateProviderPayload) =>
  request<ProviderModels>('/models/providers', {
    method: 'POST',
    body: JSON.stringify(providerBody(payload)),
  })

export const updateProvider = (providerId: string, payload: UpdateProviderPayload) =>
  request<ProviderModels>(`/models/providers/${encodeURIComponent(providerId)}`, {
    method: 'PATCH',
    body: JSON.stringify(updateProviderBody(payload)),
  })

export const deleteProvider = (providerId: string) =>
  request<Record<string, never>>(`/models/providers/${encodeURIComponent(providerId)}`, {
    method: 'DELETE',
  })

export const refreshProvider = (providerId: string) =>
  request<ProviderModels>(`/models/providers/${encodeURIComponent(providerId)}/refresh`, {
    method: 'POST',
  })

export const listProviderModels = (providerId: string, signal?: AbortSignal) =>
  request<{ models: Model[] }>(`/models/providers/${encodeURIComponent(providerId)}/models`, {
    method: 'GET',
    signal,
  }).then((data) => expectList<Model>(data?.models, '模型列表格式不正确'))

export const listBindings = (signal?: AbortSignal) =>
  request<{ bindings: Binding[] }>('/models/bindings', { method: 'GET', signal }).then((data) =>
    expectList<Binding>(data?.bindings, 'CLI 绑定列表格式不正确'),
  )

export const createBinding = (payload: CreateBindingPayload) =>
  request<BindingResult>('/models/bindings', {
    method: 'POST',
    body: JSON.stringify(bindingBody(payload)),
  }).then((data) => data.binding)

export const updateBinding = (bindingId: string, payload: UpdateBindingPayload) =>
  request<BindingResult>(`/models/bindings/${encodeURIComponent(bindingId)}`, {
    method: 'PATCH',
    body: JSON.stringify(updateBindingBody(payload)),
  }).then((data) => data.binding)

export const deleteBinding = (bindingId: string) =>
  request<Record<string, never>>(`/models/bindings/${encodeURIComponent(bindingId)}`, {
    method: 'DELETE',
  })

export const listSelections = (signal?: AbortSignal) =>
  request<{ selections: Selection[] }>('/models/selections', { method: 'GET', signal }).then((data) =>
    expectList<Selection>(data?.selections, '模型选择列表格式不正确'),
  )

export const setSelection = (payload: SelectionRef) =>
  request<SelectionRef>('/models/selections', {
    method: 'POST',
    body: JSON.stringify({
      cli_key: payload.cli_key,
      binding_id: payload.binding_id,
      model_ref: payload.model_ref,
      ...(payload.session_id !== undefined ? { session_id: payload.session_id } : {}),
    }),
  })

export { ChatApiError, describeError }
