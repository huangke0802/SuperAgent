import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type AgentKind = 'standard' | 'super'
export type AgentModelMode = 'default' | 'pinned'

export type AgentSkill = {
  skill_id: string
  title: string
  description: string
  position: number
  available: boolean
}

export type AgentConnector = {
  connector_id: string
  name: string
  allowed_tools: string[]
}

export type AgentCurrentSession = {
  session_id: string
  title: string
  status: string
  updated_at: string | null
}

export type AgentInviteStatus =
  | 'pending_owner'
  | 'pending_invitee'
  | 'accepted'
  | 'declined'
  | 'cancelled'
  | 'expired'

export type AgentMember = {
  user_id: string
  username?: string
  display_name?: string
  role?: 'owner' | 'member' | string
  joined_at?: string | null
  can_remove?: boolean
  can_leave?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type AgentInvite = {
  invite_id: string
  agent_id: string
  invitee_user_id?: string | null
  invitee_username?: string | null
  status?: AgentInviteStatus | string
  created_at?: string
  updated_at?: string
  can_confirm?: boolean
  can_accept?: boolean
  can_decline?: boolean
  can_cancel?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type Agent = {
  agent_id: string
  kind: AgentKind
  name: string
  role_description: string
  persona: string
  avatar_url: string | null
  model_mode: AgentModelMode
  execution_config_ref: string | null
  agent_revision: number
  deleted_at: string | null
  created_at: string
  updated_at: string
  skills: AgentSkill[]
  connectors: AgentConnector[]
  current_session: AgentCurrentSession | null
  /** Section 14 collaboration fields; optional for older responses. */
  is_personal?: boolean
  personal?: boolean
  scope?: string
  owner_user_id?: string | null
  my_role?: string | null
  can_invite?: boolean
  actions?: string[]
  invites?: AgentInvite[]
  members?: AgentMember[]
  [key: string]: unknown
}

export type AgentSession = {
  session_id: string
  title: string
  status: string
  archived_at: string | null
  current: boolean
  updated_at: string
  created_at: string
}

export type AgentConnectorPayload = {
  connector_id: string
  allowed_tools: string[]
}

/** SuperAgent creation is deliberately not part of the UI or this payload. */
export type AgentPayload = {
  name: string
  role_description: string
  persona: string
  avatar_url?: string | null
  model_mode: AgentModelMode
  execution_config_ref?: string | null
  skill_ids: string[]
  connectors: AgentConnectorPayload[]
}

export type AgentInvitePayload = {
  user_id?: string
  username?: string
  role?: 'owner' | 'member' | string
}

export type AgentInviteActionResult = {
  invite?: AgentInvite
  member?: AgentMember
  status?: string
  reused?: boolean
  [key: string]: unknown
}

export type AgentListResult = {
  agents: Agent[]
  current_sessions?: Record<string, AgentCurrentSession | null>
}

export type AgentDetailResult = {
  agent: Agent
  sessions?: AgentSession[]
}

export type AgentCreateResult = {
  agent: Agent
  session: AgentSession | AgentCurrentSession | null
}

export type AgentDeleteResult = {
  agent_id: string
  deleted_at: string
}

type ResponseCode = string | number

type Envelope<T> = {
  code: ResponseCode
  message: string
  data: T
  request_id?: string
}

const API = '/api/v1/agents'

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response
  const url = path.startsWith('/api/') ? path : `${API}${path}`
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

function agentPath(agentId: string): string {
  return `/${encodeURIComponent(agentId)}`
}

function sessionPath(agentId: string, sessionId: string): string {
  return `${agentPath(agentId)}/sessions/${encodeURIComponent(sessionId)}`
}

function payloadBody(payload: Partial<AgentPayload>): string {
  return JSON.stringify(payload)
}

function invalid(message: string): ChatApiError {
  return new ChatApiError({ status: 200, code: 'INVALID_RESPONSE', message, requestId: null })
}

function asObject(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

/** Section 14 permissions come from the backend; absence means "not denied". */
export function actionAllowed(source: unknown, action: string): boolean {
  const record = asObject(source)
  const explicit = record[`can_${action}`] ?? record[`${action}_allowed`]
  if (typeof explicit === 'boolean') return explicit
  const actions = record.actions ?? record.available_actions ?? record.permissions
  if (Array.isArray(actions)) return actions.some((item) => String(item) === action)
  return true
}

/** Personal SuperAgents never expose an invite entry point. */
export function isPersonalAgent(agent: Agent, currentUserId?: string | null): boolean {
  const scope = String(agent.scope ?? '').toLowerCase()
  if (agent.is_personal === true || agent.personal === true || scope === 'personal') return true
  return (
    agent.kind === 'super' &&
    Boolean(currentUserId) &&
    Boolean(agent.owner_user_id) &&
    agent.owner_user_id === currentUserId
  )
}

export function canInviteAgent(agent: Agent, currentUserId?: string | null): boolean {
  return !isPersonalAgent(agent, currentUserId) && actionAllowed(agent, 'invite')
}

export function agentInvitesOf(source: unknown): AgentInvite[] {
  const record = asObject(source)
  for (const key of ['invites', 'agent_invites', 'pending_invites']) {
    const value = record[key]
    if (Array.isArray(value)) return value.map((item) => asObject(item) as AgentInvite)
  }
  return []
}

export function agentMembersOf(source: unknown): AgentMember[] {
  const record = asObject(source)
  for (const key of ['members', 'agent_members']) {
    const value = record[key]
    if (Array.isArray(value)) return value.map((item) => asObject(item) as AgentMember)
  }
  return []
}

export const listAgents = (signal?: AbortSignal) =>
  request<AgentListResult>('', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.agents)) throw invalid('Agent 列表格式不正确')
    return data
  })

export const fetchAgent = (agentId: string, signal?: AbortSignal) =>
  request<AgentDetailResult>(agentPath(agentId), { method: 'GET', signal }).then((data) => {
    if (!data?.agent) throw invalid('Agent 详情格式不正确')
    if (data.sessions !== undefined && !Array.isArray(data.sessions)) throw invalid('Agent 详情格式不正确')
    return { ...data, sessions: Array.isArray(data.sessions) ? data.sessions : [] }
  })

export const createAgent = (payload: AgentPayload) =>
  request<AgentCreateResult>('', {
    method: 'POST',
    body: payloadBody(payload),
  })

export const updateAgent = (agentId: string, payload: Partial<AgentPayload>) =>
  request<{ agent: Agent }>(agentPath(agentId), {
    method: 'PUT',
    body: payloadBody(payload),
  }).then((data) => {
    if (!data?.agent) throw invalid('Agent 更新结果格式不正确')
    return data.agent
  })

export const deleteAgent = (agentId: string) =>
  request<AgentDeleteResult>(agentPath(agentId), { method: 'DELETE' })

export const listAgentSessions = (agentId: string, signal?: AbortSignal) =>
  request<{ sessions: AgentSession[] }>(`${agentPath(agentId)}/sessions`, {
    method: 'GET',
    signal,
  }).then((data) => {
    if (!Array.isArray(data?.sessions)) throw invalid('Agent 会话列表格式不正确')
    return data.sessions
  })

export const createAgentSession = (agentId: string) =>
  request<{ session: AgentSession }>(`${agentPath(agentId)}/sessions`, {
    method: 'POST',
    body: '{}',
  }).then((data) => {
    if (!data?.session) throw invalid('新建 Agent 会话结果格式不正确')
    return data.session
  })

export const selectAgentSession = (agentId: string, sessionId: string) =>
  request<{ session: AgentSession }>(`${sessionPath(agentId, sessionId)}/select`, {
    method: 'POST',
    body: '{}',
  }).then((data) => {
    if (!data?.session) throw invalid('选择 Agent 会话结果格式不正确')
    return data.session
  })

function inviteActionPath(inviteId: string, action: 'confirm' | 'accept' | 'decline' | 'cancel'): string {
  return `/api/v1/agent-invites/${encodeURIComponent(inviteId)}/${action}`
}

export const createAgentInvite = (agentId: string, payload: AgentInvitePayload) =>
  request<{ invite?: AgentInvite } & AgentInvite>(`${agentPath(agentId)}/invites`, {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const invite = data?.invite ?? (data as AgentInvite)
    if (!invite?.invite_id) throw invalid('创建 Agent 邀请结果格式不正确')
    return invite
  })

export const confirmAgentInvite = (inviteId: string, requestId?: string) =>
  request<AgentInviteActionResult>(inviteActionPath(inviteId, 'confirm'), {
    method: 'POST',
    body: JSON.stringify(requestId ? { request_id: requestId } : {}),
  })

export const acceptAgentInvite = (inviteId: string, requestId?: string) =>
  request<AgentInviteActionResult>(inviteActionPath(inviteId, 'accept'), {
    method: 'POST',
    body: JSON.stringify(requestId ? { request_id: requestId } : {}),
  })

export const declineAgentInvite = (inviteId: string, requestId?: string) =>
  request<AgentInviteActionResult>(inviteActionPath(inviteId, 'decline'), {
    method: 'POST',
    body: JSON.stringify(requestId ? { request_id: requestId } : {}),
  })

export const cancelAgentInvite = (inviteId: string, requestId?: string) =>
  request<AgentInviteActionResult>(inviteActionPath(inviteId, 'cancel'), {
    method: 'POST',
    body: JSON.stringify(requestId ? { request_id: requestId } : {}),
  })

export const listAgentMembers = (agentId: string, signal?: AbortSignal) =>
  request<{ members: AgentMember[] }>(`${agentPath(agentId)}/members`, { method: 'GET', signal }).then(
    (data) => {
      if (!Array.isArray(data?.members)) throw invalid('Agent 成员列表格式不正确')
      return data.members
    },
  )

export const removeAgentMember = (agentId: string, userId: string) =>
  request<{ user_id: string; status?: string }>(
    `${agentPath(agentId)}/members/${encodeURIComponent(userId)}`,
    { method: 'DELETE' },
  )

export { ChatApiError, describeError }
