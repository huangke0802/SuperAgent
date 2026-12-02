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

export type AgentListResult = {
  agents: Agent[]
  current_sessions?: Record<string, AgentCurrentSession | null>
}

export type AgentDetailResult = {
  agent: Agent
  sessions: AgentSession[]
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
  const successful = body != null && (body.code === 'OK' || body.code === 0)
  if (!response.ok || !successful) {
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

export const listAgents = (signal?: AbortSignal) =>
  request<AgentListResult>('', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.agents)) throw invalid('Agent 列表格式不正确')
    return data
  })

export const fetchAgent = (agentId: string, signal?: AbortSignal) =>
  request<AgentDetailResult>(agentPath(agentId), { method: 'GET', signal }).then((data) => {
    if (!data?.agent || !Array.isArray(data.sessions)) throw invalid('Agent 详情格式不正确')
    return data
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

export { ChatApiError, describeError }
