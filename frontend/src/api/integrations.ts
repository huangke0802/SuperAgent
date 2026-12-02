import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type IntegrationField = {
  key: string
  label: string
  secret: boolean
  value: string | null
  set: boolean
  options: { value: string; label: string }[]
}

export type Integration = {
  key: string
  name: string
  enabled: boolean
  configured: boolean
  callback_url: string | null
  status: string | null
  last_error: string | null
  fields: IntegrationField[]
  usage: string
  description: string
}

export type IntegrationPayload = {
  enabled: boolean
  values: Record<string, string>
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const API = '/api/v1/admin/integrations'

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

export const listIntegrations = (signal?: AbortSignal) =>
  request<{ integrations: Integration[] }>('', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.integrations)) {
      throw new ChatApiError({
        status: 200,
        code: 'INVALID_RESPONSE',
        message: '连接配置列表格式不正确',
        requestId: null,
      })
    }
    return data.integrations
  })

export const saveIntegration = (key: string, payload: IntegrationPayload) =>
  request<Integration>(`/${encodeURIComponent(key)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export { ChatApiError, describeError }
