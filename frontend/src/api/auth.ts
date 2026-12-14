import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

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
  /** Section 14 identity fields; optional while older sessions are still valid. */
  company_id?: string
  company_role?: 'admin' | 'member' | string
  display_name?: string
  status?: 'active' | 'disabled' | string
  auth_version?: number
  csrf_token?: string | null
}

export type UserRole = 'admin' | 'member'
export type UserStatus = 'active' | 'disabled'

export type AdminUser = {
  user_id: string
  username: string
  display_name?: string
  company_role?: UserRole | string
  status?: UserStatus | string
  auth_version?: number
  version?: number
  expected_version?: number
  email?: string | null
  created_at?: string
  updated_at?: string
  is_admin?: boolean
  is_last_admin?: boolean
  can_edit?: boolean
  can_disable?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type DirectoryUser = {
  user_id: string
  username: string
  display_name?: string
  company_id?: string
  company_role?: UserRole | string
  status?: UserStatus | string
  [key: string]: unknown
}

export type CreateUserPayload = {
  username: string
  display_name?: string
  company_role?: UserRole
  status?: UserStatus
  email?: string
}

export type PatchUserPayload = {
  expected_version: number
  display_name?: string
  company_role?: UserRole
  status?: UserStatus
  email?: string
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
  const url = path.startsWith('/api/') ? path : `${AUTH}${path}`
  try {
    response = await fetch(url, {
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

function invalidResponse(message: string): ChatApiError {
  return new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message, requestId: null })
}

export const listUsers = (signal?: AbortSignal) =>
  request<{ users: AdminUser[] }>('/api/v1/admin/users', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.users)) throw invalidResponse('用户列表格式不正确')
    return data.users
  })

export const createUser = (payload: CreateUserPayload) =>
  request<{ user: AdminUser; temporary_password?: string }>('/api/v1/admin/users', {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    if (!data?.user) throw invalidResponse('创建用户结果格式不正确')
    return data
  })

export const patchUser = (userId: string, payload: PatchUserPayload) =>
  request<{ user?: AdminUser } & AdminUser>(`/api/v1/admin/users/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) => {
    const user = data?.user ?? (data as AdminUser | undefined)
    if (!user?.user_id) throw invalidResponse('更新用户结果格式不正确')
    return user
  })

export const listDirectoryUsers = (signal?: AbortSignal) =>
  request<{ users: DirectoryUser[] }>('/api/v1/directory/users', { method: 'GET', signal }).then(
    (data) => {
      if (!Array.isArray(data?.users)) throw invalidResponse('通讯录用户列表格式不正确')
      return data.users
    },
  )
