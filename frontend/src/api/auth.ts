import { ChatApiError, describeError } from './chat.ts'

export { ChatApiError, describeError }

export type RegisterOrganizationPayload = {
  organization_name: string
  organization_slug: string
}

export type RegisterOrganizationResult = {
  organization_id: string
  organization_slug: string
  organization_name: string
  username: string
  temporary_password: string
}

export type LoginPayload = {
  organization_slug: string
  username: string
  password: string
}

export type AuthIdentity = {
  user_id: string
  username: string
  organization_id: string
  organization_slug: string
  organization_name: string
  is_admin: boolean
  identity_id: string
  must_change_password: boolean
}

export type ChangePasswordPayload = {
  current_password: string
  new_password: string
  confirm_password: string
}

type Envelope<T> = { code: string; message: string; data: T; request_id?: string }

const AUTH = '/api/v1/auth'

/** True only for an HTTP 401 returned by the auth API. */
export function isUnauthorizedError(error: unknown): boolean {
  return error instanceof ChatApiError && error.status === 401
}

/** True when the backend refuses business requests until the initial password is changed. */
export function isPasswordChangeRequired(error: unknown): boolean {
  return (
    error instanceof ChatApiError &&
    error.status === 403 &&
    error.code === 'PASSWORD_CHANGE_REQUIRED'
  )
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${AUTH}${path}`, {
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
    throw new ChatApiError({
      status: response.status,
      code: body?.code ?? `HTTP_${response.status}`,
      message: body?.message ?? '服务返回了无法识别的内容',
      requestId: body?.request_id ?? response.headers.get('X-Request-ID'),
    })
  }
  return body.data
}

export const registerOrganization = (payload: RegisterOrganizationPayload) =>
  request<RegisterOrganizationResult>('/register', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const login = (payload: LoginPayload) =>
  request<AuthIdentity>('/login', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const fetchMe = (signal?: AbortSignal) =>
  request<AuthIdentity>('/me', { method: 'GET', signal })

export const logout = () =>
  request<Record<string, never>>('/logout', { method: 'POST', body: '{}' })

export const changePassword = (payload: ChangePasswordPayload) =>
  request<AuthIdentity>('/change-password', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
