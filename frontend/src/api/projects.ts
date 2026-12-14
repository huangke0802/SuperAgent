import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type ProjectStatus = 'active' | 'archived'
export type ProjectRole = 'lead' | 'member' | string

export type ProjectInviteStatus =
  | 'pending'
  | 'accepted'
  | 'declined'
  | 'cancelled'
  | 'expired'

export type ProjectMember = {
  user_id: string
  username?: string
  display_name?: string
  role?: ProjectRole
  joined_at?: string | null
  can_remove?: boolean
  can_leave?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type ProjectAgent = {
  agent_id: string
  name?: string
  role?: string
  added_at?: string | null
  can_remove?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type ProjectInvite = {
  invite_id: string
  project_id: string
  invitee_user_id?: string | null
  invitee_username?: string | null
  status?: ProjectInviteStatus | string
  created_at?: string
  updated_at?: string
  can_accept?: boolean
  can_decline?: boolean
  can_cancel?: boolean
  actions?: string[]
  [key: string]: unknown
}

export type ProjectBrief = {
  project_id?: string
  content: string
  version?: number
  expected_version?: number
  updated_at?: string | null
  [key: string]: unknown
}

export type ProjectMemory = {
  memory_id: string
  title?: string
  content: string
  created_at?: string | null
  [key: string]: unknown
}

export type ProjectRepo = {
  repo_id: string
  name?: string
  url: string
  provider?: string | null
  default_branch?: string | null
  created_at?: string | null
  [key: string]: unknown
}

export type ProjectFile = {
  file_id: string
  path: string
  title?: string
  description?: string | null
  repo_id?: string | null
  created_at?: string | null
  [key: string]: unknown
}

export type ProjectTask = {
  task_id: string
  title?: string
  goal: string
  status?: string
  created_at?: string | null
  updated_at?: string | null
  [key: string]: unknown
}

export type Project = {
  project_id: string
  name: string
  description?: string
  status?: ProjectStatus | string
  lead_user_id?: string | null
  lead?: string | null
  created_at?: string
  updated_at?: string
  archived_at?: string | null
  member_count?: number
  agent_count?: number
  my_role?: string | null
  can_edit?: boolean
  can_archive?: boolean
  can_reopen?: boolean
  can_invite?: boolean
  can_add_agent?: boolean
  actions?: string[]
  members?: ProjectMember[]
  agents?: ProjectAgent[]
  invites?: ProjectInvite[]
  [key: string]: unknown
}

export type CreateProjectPayload = {
  name: string
  description?: string
}

export type PatchProjectPayload = {
  name?: string
  description?: string
  lead_user_id?: string
  status?: ProjectStatus | string
  expected_version?: number
}

export type CreateProjectInvitePayload = {
  user_id?: string
  username?: string
  role?: ProjectRole
}

export type ProjectInviteActionPayload = {
  request_id?: string
}

export type ProjectActionResult = {
  invite?: ProjectInvite
  project?: Project
  status?: string
  reused?: boolean
  [key: string]: unknown
}

export type PatchProjectBriefPayload = {
  content: string
  expected_version?: number
}

export type CreateProjectMemoryPayload = {
  content: string
  title?: string
}

export type CreateProjectRepoPayload = {
  url: string
  name?: string
  provider?: string
  default_branch?: string
}

export type CreateProjectFilePayload = {
  path: string
  title?: string
  description?: string
  repo_id?: string
}

export type CreateProjectTaskPayload = {
  goal: string
  title?: string
  acceptance_criteria?: string[]
  agent_id?: string
}

type ResponseCode = string | number

type Envelope<T> = {
  code: ResponseCode
  message: string
  data: T
  request_id?: string
}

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

function asObject(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function bodyOf(payload?: ProjectInviteActionPayload): string {
  return JSON.stringify(payload?.request_id ? { request_id: payload.request_id } : {})
}

function projectPath(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`
}

function invitePath(inviteId: string, action: 'accept' | 'decline' | 'cancel'): string {
  return `/project-invites/${encodeURIComponent(inviteId)}/${action}`
}

/** Project permissions are read from the backend payload, never from local roles. */
export function actionAllowed(source: unknown, action: string): boolean {
  const record = asObject(source)
  const explicit = record[`can_${action}`] ?? record[`${action}_allowed`]
  if (typeof explicit === 'boolean') return explicit
  const actions = record.actions ?? record.available_actions ?? record.permissions
  if (Array.isArray(actions)) return actions.some((item) => String(item) === action)
  return true
}

export function projectIdOf(source: unknown): string {
  const record = asObject(source)
  for (const key of ['project_id', 'id']) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return value
  }
  return ''
}

export function inviteIdOf(source: unknown): string {
  const record = asObject(source)
  for (const key of ['invite_id', 'invitation_id', 'id']) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return value
  }
  return ''
}

function arrayOf(source: unknown, keys: string[]): unknown[] {
  const record = asObject(source)
  for (const key of keys) {
    const value = record[key]
    if (Array.isArray(value)) return value
  }
  return []
}

export function projectMembersOf(source: unknown): ProjectMember[] {
  return arrayOf(source, ['members', 'project_members']).map((item) => asObject(item) as ProjectMember)
}

export function projectAgentsOf(source: unknown): ProjectAgent[] {
  return arrayOf(source, ['agents', 'project_agents']).map((item) => asObject(item) as ProjectAgent)
}

export function projectInvitesOf(source: unknown): ProjectInvite[] {
  return arrayOf(source, ['invites', 'project_invites', 'pending_invites']).map(
    (item) => asObject(item) as ProjectInvite,
  )
}

function projectOf(source: unknown): Project | null {
  const record = asObject(source)
  const candidate = (record.project ?? source) as Project
  return projectIdOf(candidate) ? candidate : null
}

export const listProjects = (signal?: AbortSignal) =>
  request<{ projects: Project[] }>('/projects', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.projects)) throw invalid('项目列表格式不正确')
    return data.projects
  })

export const createProject = (payload: CreateProjectPayload) =>
  request<{ project?: Project } & Partial<Project>>('/projects', {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const project = projectOf(data)
    if (!project) throw invalid('创建项目结果格式不正确')
    return project
  })

export const fetchProject = (projectId: string, signal?: AbortSignal) =>
  request<{ project?: Project } & Partial<Project>>(projectPath(projectId), { method: 'GET', signal }).then(
    (data) => {
      const project = projectOf(data)
      if (!project) throw invalid('项目详情格式不正确')
      return project
    },
  )

export const patchProject = (projectId: string, payload: PatchProjectPayload) =>
  request<{ project?: Project } & Partial<Project>>(projectPath(projectId), {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) => {
    const project = projectOf(data)
    if (!project) throw invalid('项目更新结果格式不正确')
    return project
  })

export const createProjectInvite = (projectId: string, payload: CreateProjectInvitePayload) =>
  request<{ invite?: ProjectInvite } & Partial<ProjectInvite>>(`${projectPath(projectId)}/invites`, {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const invite = (asObject(data).invite ?? data) as ProjectInvite
    if (!inviteIdOf(invite)) throw invalid('创建项目邀请结果格式不正确')
    return invite
  })

export const acceptProjectInvite = (inviteId: string, payload?: ProjectInviteActionPayload) =>
  request<ProjectActionResult>(invitePath(inviteId, 'accept'), { method: 'POST', body: bodyOf(payload) })

export const declineProjectInvite = (inviteId: string, payload?: ProjectInviteActionPayload) =>
  request<ProjectActionResult>(invitePath(inviteId, 'decline'), { method: 'POST', body: bodyOf(payload) })

export const cancelProjectInvite = (inviteId: string, payload?: ProjectInviteActionPayload) =>
  request<ProjectActionResult>(invitePath(inviteId, 'cancel'), { method: 'POST', body: bodyOf(payload) })

export const fetchProjectMember = (projectId: string, userId: string, signal?: AbortSignal) =>
  request<{ member?: ProjectMember } & Partial<ProjectMember>>(
    `${projectPath(projectId)}/members/${encodeURIComponent(userId)}`,
    { method: 'GET', signal },
  ).then((data) => {
    const member = (asObject(data).member ?? data) as ProjectMember
    if (!member?.user_id) throw invalid('项目成员格式不正确')
    return member
  })

export const removeProjectMember = (projectId: string, userId: string) =>
  request<{ user_id: string; status?: string }>(
    `${projectPath(projectId)}/members/${encodeURIComponent(userId)}`,
    { method: 'DELETE' },
  )

export const addProjectAgent = (projectId: string, agentId: string) =>
  request<{ agent?: ProjectAgent } & Partial<ProjectAgent>>(
    `${projectPath(projectId)}/agents/${encodeURIComponent(agentId)}`,
    { method: 'POST', body: '{}' },
  ).then((data) => {
    const agent = (asObject(data).agent ?? data) as ProjectAgent
    if (!agent?.agent_id) throw invalid('项目 Agent 结果格式不正确')
    return agent
  })

export const removeProjectAgent = (projectId: string, agentId: string) =>
  request<{ agent_id: string; status?: string }>(
    `${projectPath(projectId)}/agents/${encodeURIComponent(agentId)}`,
    { method: 'DELETE' },
  )

export const fetchProjectBrief = (projectId: string, signal?: AbortSignal) =>
  request<{ brief?: ProjectBrief } & Partial<ProjectBrief>>(`${projectPath(projectId)}/brief`, {
    method: 'GET',
    signal,
  }).then((data) => {
    const brief = (asObject(data).brief ?? data) as ProjectBrief
    if (typeof brief?.content !== 'string') throw invalid('项目简报格式不正确')
    return brief
  })

export const patchProjectBrief = (projectId: string, payload: PatchProjectBriefPayload) =>
  request<{ brief?: ProjectBrief } & Partial<ProjectBrief>>(`${projectPath(projectId)}/brief`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  }).then((data) => {
    const brief = (asObject(data).brief ?? data) as ProjectBrief
    if (typeof brief?.content !== 'string') throw invalid('项目简报保存结果格式不正确')
    return brief
  })

export const listProjectMemory = (projectId: string, signal?: AbortSignal) =>
  request<{ memory?: ProjectMemory[]; entries?: ProjectMemory[]; memories?: ProjectMemory[] }>(
    `${projectPath(projectId)}/memory`,
    { method: 'GET', signal },
  ).then((data) => {
    const entries = arrayOf(data, ['memory', 'entries', 'memories'])
    if (data?.memory !== undefined && !Array.isArray(data.memory)) throw invalid('项目记忆格式不正确')
    return entries.map((item) => asObject(item) as ProjectMemory)
  })

export const createProjectMemory = (projectId: string, payload: CreateProjectMemoryPayload) =>
  request<{ memory?: ProjectMemory } & Partial<ProjectMemory>>(`${projectPath(projectId)}/memory`, {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const memory = (asObject(data).memory ?? data) as ProjectMemory
    if (!memory?.memory_id || typeof memory.content !== 'string') throw invalid('项目记忆保存结果格式不正确')
    return memory
  })

export const listProjectRepos = (projectId: string, signal?: AbortSignal) =>
  request<{ repos?: ProjectRepo[]; repositories?: ProjectRepo[] }>(`${projectPath(projectId)}/repos`, {
    method: 'GET',
    signal,
  }).then((data) => {
    const repos = arrayOf(data, ['repos', 'repositories'])
    if (data?.repos !== undefined && !Array.isArray(data.repos)) throw invalid('项目仓库格式不正确')
    return repos.map((item) => asObject(item) as ProjectRepo)
  })

export const createProjectRepo = (projectId: string, payload: CreateProjectRepoPayload) =>
  request<{ repo?: ProjectRepo } & Partial<ProjectRepo>>(`${projectPath(projectId)}/repos`, {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const repo = (asObject(data).repo ?? data) as ProjectRepo
    if (!repo?.repo_id || typeof repo.url !== 'string') throw invalid('项目仓库保存结果格式不正确')
    return repo
  })

export const listProjectFiles = (projectId: string, signal?: AbortSignal) =>
  request<{ files: ProjectFile[] }>(`${projectPath(projectId)}/files`, { method: 'GET', signal }).then(
    (data) => {
      if (!Array.isArray(data?.files)) throw invalid('项目文件索引格式不正确')
      return data.files
    },
  )

export const createProjectFile = (projectId: string, payload: CreateProjectFilePayload) =>
  request<{ file?: ProjectFile } & Partial<ProjectFile>>(`${projectPath(projectId)}/files`, {
    method: 'POST',
    body: JSON.stringify(payload),
  }).then((data) => {
    const file = (asObject(data).file ?? data) as ProjectFile
    if (!file?.file_id || typeof file.path !== 'string') throw invalid('项目文件索引保存结果格式不正确')
    return file
  })

export const listProjectTasks = (projectId: string, signal?: AbortSignal) =>
  request<{ tasks: ProjectTask[] }>(`${projectPath(projectId)}/tasks`, { method: 'GET', signal }).then(
    (data) => {
      if (!Array.isArray(data?.tasks)) throw invalid('项目任务格式不正确')
      return data.tasks
    },
  )

export const createProjectTask = (projectId: string, payload: CreateProjectTaskPayload) =>
  request<{ task_id: string; status?: string; reused?: boolean }>(
    `${projectPath(projectId)}/tasks`,
    { method: 'POST', body: JSON.stringify(payload) },
  )

export const archiveProject = (projectId: string) =>
  request<{ project?: Project } & Partial<Project>>(`${projectPath(projectId)}/archive`, {
    method: 'POST',
    body: '{}',
  }).then((data) => {
    const project = projectOf(data)
    if (!project) throw invalid('项目归档结果格式不正确')
    return project
  })

export const reopenProject = (projectId: string) =>
  request<{ project?: Project } & Partial<Project>>(`${projectPath(projectId)}/reopen`, {
    method: 'POST',
    body: '{}',
  }).then((data) => {
    const project = projectOf(data)
    if (!project) throw invalid('项目恢复结果格式不正确')
    return project
  })

export { ChatApiError, describeError }
