import { ChatApiError, describeError, notifyAuthFailure } from './chat.ts'

export type Skill = {
  skill_id: string
  name: string
  description: string
  content: string
  created_at: string
  updated_at: string
}

/** List rows may omit `content`; read a single skill before editing it. */
export type SkillSummary = Omit<Skill, 'content'> & { content?: string }

export type SkillPayload = {
  name: string
  description: string
  content: string
}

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

function skillBody(payload: SkillPayload): Record<string, unknown> {
  return {
    name: payload.name,
    description: payload.description,
    content: payload.content,
  }
}

export const listSkills = (signal?: AbortSignal) =>
  request<{ skills: SkillSummary[] }>('/skills', { method: 'GET', signal }).then((data) => {
    if (!Array.isArray(data?.skills)) {
      throw new ChatApiError({
        status: 200,
        code: 'INVALID_RESPONSE',
        message: 'Skill 列表格式不正确',
        requestId: null,
      })
    }
    return data.skills
  })

export const fetchSkill = (skillId: string, signal?: AbortSignal) =>
  request<Skill>(`/skills/${encodeURIComponent(skillId)}`, { method: 'GET', signal })

export const createSkill = (payload: SkillPayload) =>
  request<Skill>('/skills', {
    method: 'POST',
    body: JSON.stringify(skillBody(payload)),
  })

export const updateSkill = (skillId: string, payload: SkillPayload) =>
  request<Skill>(`/skills/${encodeURIComponent(skillId)}`, {
    method: 'PUT',
    body: JSON.stringify(skillBody(payload)),
  })

export const deleteSkill = (skillId: string) =>
  request<Record<string, never>>(`/skills/${encodeURIComponent(skillId)}`, { method: 'DELETE' })

export { ChatApiError, describeError }
