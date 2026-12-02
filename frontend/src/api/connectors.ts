import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type ToolSchema = {
  name: string
  description: string
  input_schema?: Record<string, unknown>
}

export type Connector = {
  connector_id: string
  name: string
  description: string
  endpoint: string
  protocol: string
  auth_method: 'none' | 'personal_token' | 'shared_token' | 'oauth'
  enabled: boolean
  authorized: boolean
  kind: string
  system: boolean
  transport: string
  status:
    | 'disabled'
    | 'notSetUp'
    | 'noToken'
    | 'ready'
    | 'connected'
    | 'error'
  last_error: string | null
  needs_authorization: boolean
  account: string | null
  oauth_configured: boolean
  company_secret_set: boolean
  authorized_count: number
  set_up: boolean
  site: string | null
  needs_account: boolean
  token_env: string | null
  usage: string
  bind_code: string | null
  config_revision: number
  test_status:
    | 'disabled'
    | 'untested'
    | 'stale'
    | 'available'
    | 'authorization_required'
    | 'unreachable'
    | 'protocol_error'
  test_checked_at: string | null
  available_tool_count: number
  allowed_tools: string[]
  usable_tools: ToolSchema[]
  discovered_tools: ToolSchema[]
  created_at: string | null
  updated_at: string | null
}

export type ConnectorPayload = {
  name: string
  description: string
  endpoint: string
  auth_method: 'none' | 'personal_token' | 'shared_token'
  allowed_tools: string[]
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const API = '/api/v1/connectors'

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

export const listConnectors = (signal?: AbortSignal) =>
  request<{ connectors: Connector[] }>('', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.connectors)) {
      throw new ChatApiError({
        status: 200,
        code: 'INVALID_RESPONSE',
        message: '连接列表格式不正确',
        requestId: null,
      })
    }
    return data.connectors
  })

export const fetchConnector = (connectorId: string, signal?: AbortSignal) =>
  request<Connector>(`/${encodeURIComponent(connectorId)}`, { method: 'GET', signal })

export const createConnector = (payload: ConnectorPayload) =>
  request<Connector>('', { method: 'POST', body: JSON.stringify(payload) })

export const updateConnector = (connectorId: string, payload: ConnectorPayload) =>
  request<Connector>(`/${encodeURIComponent(connectorId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const setConnectorEnabled = (connectorId: string, enabled: boolean) =>
  request<Connector>(`/${encodeURIComponent(connectorId)}/${enabled ? 'enable' : 'disable'}`, {
    method: 'POST',
  })

export const deleteConnector = (connectorId: string) =>
  request<{ connector_id: string; deleted: boolean }>(`/${encodeURIComponent(connectorId)}`, {
    method: 'DELETE',
  })

export const saveCredential = (connectorId: string, token: string, account?: string) =>
  request<{
    connector_id: string
    authorized: boolean
    credential_version: number
    account_hint: string | null
    message: string
  }>(`/${encodeURIComponent(connectorId)}/credential`, {
    method: 'PUT',
    body: JSON.stringify({ token, account: account || undefined }),
  })

export const revokeCredential = (connectorId: string) =>
  request<{ connector_id: string; revoked: boolean; authorized: boolean; message: string }>(
    `/${encodeURIComponent(connectorId)}/credential`,
    { method: 'DELETE' },
  )

export type TestResult = Connector & {
  discovered_tools: ToolSchema[]
  usable_tool_count: number
  error_category: string | null
  error_message: string | null
  sdk_version: string | null
  protocol_version: string | null
  server_name: string | null
  server_version: string | null
}

export const testConnector = (connectorId: string) =>
  request<TestResult>(`/${encodeURIComponent(connectorId)}/test`, { method: 'POST' })

export { ChatApiError, describeError }
