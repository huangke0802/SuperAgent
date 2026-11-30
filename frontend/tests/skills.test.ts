/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { ChatApiError, UNAUTHORIZED_EVENT, describeError } from '../src/api/chat.ts'
import { createSkill, deleteSkill, describeError as describeSkillError, fetchSkill, listSkills, updateSkill } from '../src/api/skills.ts'

type Reply = {
  status?: number
  code?: string | null
  message?: string
  data?: unknown
  requestId?: string | null
  fail?: unknown
}

type Call = { url: string; init?: RequestInit }

function mockFetch(queue: Reply[]) {
  const calls: Call[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = queue.shift() ?? { status: 200, data: {} }
    if ('fail' in reply) throw reply.fail
    const body: Record<string, unknown> = {
      code: reply.code === undefined ? 'OK' : reply.code,
      message: reply.message ?? '',
      data: reply.data ?? {},
    }
    if (reply.requestId !== null) body.request_id = reply.requestId ?? 'req-test'
    return new Response(JSON.stringify(body), {
      status: reply.status ?? 200,
      headers: { 'content-type': 'application/json' },
    })
  }
  return {
    calls,
    restore: () => {
      globalThis.fetch = original
    },
  }
}

function assertHeaders(call: Call | undefined): void {
  assert.ok(call)
  assert.equal(call.init?.credentials, 'include')
  const headers = call.init?.headers as Record<string, string>
  assert.equal(headers.Accept, 'application/json')
  assert.equal(headers['Content-Type'], 'application/json')
  assert.equal(headers['X-Requested-With'], 'SuperAgent')
}

function bodyOf(call: Call | undefined): Record<string, unknown> | undefined {
  if (!call?.init?.body) return undefined
  return JSON.parse(String(call.init.body)) as Record<string, unknown>
}

function callsOf(api: { calls: Call[] }): string[] {
  return api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`)
}

const skill = {
  skill_id: 'sk/1',
  name: '写作规范',
  description: '输出格式约束',
  content: '# 标题\n保持简洁。',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-02T00:00:00Z',
}

test('Skill CRUD follows the documented methods, urls, payloads and headers', async () => {
  const api = mockFetch([
    { data: { skills: [{ ...skill, content: undefined }] } },
    { status: 201, data: skill },
    { data: skill },
    { data: { ...skill, name: '新名称' } },
    { data: {} },
  ])
  const controller = new AbortController()
  try {
    const listed = await listSkills(controller.signal)
    assert.equal(listed[0]?.skill_id, 'sk/1')
    assert.equal((await createSkill({ name: skill.name, description: skill.description, content: skill.content })).skill_id, 'sk/1')
    assert.deepEqual(await fetchSkill('sk/1'), skill)
    assert.equal((await updateSkill('sk/1', { name: '新名称', description: skill.description, content: skill.content })).name, '新名称')
    await deleteSkill('sk/1')
    assert.deepEqual(callsOf(api), [
      'GET /api/v1/skills',
      'POST /api/v1/skills',
      'GET /api/v1/skills/sk%2F1',
      'PUT /api/v1/skills/sk%2F1',
      'DELETE /api/v1/skills/sk%2F1',
    ])
    assert.deepEqual(bodyOf(api.calls[1]), {
      name: skill.name,
      description: skill.description,
      content: skill.content,
    })
    assert.deepEqual(bodyOf(api.calls[3]), {
      name: '新名称',
      description: skill.description,
      content: skill.content,
    })
    assert.equal(bodyOf(api.calls[4]), undefined)
    assert.equal(api.calls[0]?.init?.signal, controller.signal)
    api.calls.forEach((call) => assertHeaders(call))
  } finally {
    api.restore()
  }
})

test('a 422 validation refusal keeps the backend code and message', async () => {
  const api = mockFetch([
    { status: 422, code: 'VALIDATION_ERROR', message: '名称不能为空', requestId: 'req-422' },
  ])
  try {
    await assert.rejects(
      () => createSkill({ name: '', description: '', content: '' }),
      (error: unknown) => {
        assert.ok(error instanceof ChatApiError)
        assert.equal(error.status, 422)
        assert.equal(error.code, 'VALIDATION_ERROR')
        assert.equal(describeSkillError(error), '名称不能为空 [VALIDATION_ERROR]（请求标识 req-422）')
        return true
      },
    )
  } finally {
    api.restore()
  }
})

test('404 responses for read, update and delete are mapped to ChatApiError', async () => {
  const api = mockFetch([
    { status: 404, code: 'NOT_FOUND', message: 'Skill 不存在', requestId: null },
    { status: 404, code: 'NOT_FOUND', message: 'Skill 不存在', requestId: null },
    { status: 404, code: 'NOT_FOUND', message: 'Skill 不存在', requestId: null },
  ])
  try {
    for (const operation of [
      () => fetchSkill('missing'),
      () => updateSkill('missing', { name: 'x', description: '', content: 'y' }),
      () => deleteSkill('missing'),
    ]) {
      await assert.rejects(operation, (error: unknown) => {
        assert.ok(error instanceof ChatApiError)
        assert.equal(error.status, 404)
        assert.equal(error.code, 'NOT_FOUND')
        assert.equal(describeError(error), 'Skill 不存在 [NOT_FOUND]')
        return true
      })
    }
  } finally {
    api.restore()
  }
})

test('a 401 response becomes a ChatApiError and signals the app', async () => {
  const events: string[] = []
  const originalWindow = globalThis.window
  globalThis.window = {
    dispatchEvent: (event: Event) => {
      events.push(event.type)
      return true
    },
  } as unknown as Window & typeof globalThis
  const api = mockFetch([{ status: 401, code: 'UNAUTHORIZED', message: '登录已失效' }])
  try {
    await assert.rejects(
      () => listSkills(),
      (error: unknown) =>
        error instanceof ChatApiError && error.status === 401 && error.message === '登录已失效',
    )
    assert.deepEqual(events, [UNAUTHORIZED_EVENT])
  } finally {
    api.restore()
    globalThis.window = originalWindow
  }
})

test('a malformed Skill list and a network failure are reported as ChatApiError', async () => {
  const api = mockFetch([{ data: { skills: {} } }, { fail: new Error('offline') }])
  try {
    await assert.rejects(
      () => listSkills(),
      (error: unknown) => error instanceof ChatApiError && error.code === 'INVALID_RESPONSE',
    )
    await assert.rejects(
      () => listSkills(),
      (error: unknown) => error instanceof ChatApiError && error.code === 'NETWORK_ERROR',
    )
  } finally {
    api.restore()
  }
})
