/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { UNAUTHORIZED_EVENT } from '../src/api/chat.ts'
import { canInviteAgent, isPersonalAgent, type Agent } from '../src/api/agents.ts'
import { listUsers, patchUser } from '../src/api/auth.ts'
import {
  acceptProjectInvite,
  ChatApiError,
  createProjectInvite,
  describeError,
  listProjects,
} from '../src/api/projects.ts'

type Reply = { status?: number; code?: string; message?: string; data?: unknown }

type Call = { url: string; init?: RequestInit }

function mockFetch(queue: Reply[]) {
  const calls: Call[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = queue.shift() ?? { status: 200, data: {} }
    return new Response(
      JSON.stringify({
        code: reply.code ?? 'OK',
        message: reply.message ?? '',
        data: reply.data ?? {},
        request_id: 'req-collab',
      }),
      { status: reply.status ?? 200, headers: { 'Content-Type': 'application/json' } },
    )
  }
  return {
    calls,
    restore: () => {
      globalThis.fetch = original
    },
  }
}

function bodyOf(call: Call | undefined): Record<string, unknown> | undefined {
  if (!call?.init?.body) return undefined
  return JSON.parse(String(call.init.body)) as Record<string, unknown>
}

function assertHeaders(call: Call | undefined): void {
  assert.ok(call)
  assert.equal(call.init?.credentials, 'include')
  const headers = call.init?.headers as Record<string, string>
  assert.equal(headers.Accept, 'application/json')
  assert.equal(headers['Content-Type'], 'application/json')
  assert.equal(headers['X-Requested-With'], 'SuperAgent')
}

test('project list is read from the data.projects array', async () => {
  const projects = [{ project_id: 'p1', name: '项目一' }]
  const api = mockFetch([{ data: { projects } }])
  try {
    const result = await listProjects()
    assert.deepEqual(result, projects)
    assert.equal(api.calls[0]?.url, '/api/v1/projects')
    assert.equal(api.calls[0]?.init?.method, 'GET')
    assertHeaders(api.calls[0])
  } finally {
    api.restore()
  }
})

test('project invite creation posts the documented payload', async () => {
  const api = mockFetch([{ data: { invite: { invite_id: 'i1', project_id: 'p1' } } }])
  try {
    const invite = await createProjectInvite('p/1', { user_id: 'u1', role: 'member' })
    assert.equal(invite.invite_id, 'i1')
    assert.equal(api.calls[0]?.url, '/api/v1/projects/p%2F1/invites')
    assert.equal(api.calls[0]?.init?.method, 'POST')
    assert.deepEqual(bodyOf(api.calls[0]), { user_id: 'u1', role: 'member' })
    assertHeaders(api.calls[0])
  } finally {
    api.restore()
  }
})

test('accepting a project invite is replayable with the same result', async () => {
  const accepted = { invite_id: 'i/1', project_id: 'p1', status: 'accepted', reused: false }
  const api = mockFetch([{ data: accepted }, { data: { ...accepted, reused: true } }])
  try {
    const first = await acceptProjectInvite('i/1')
    const replay = await acceptProjectInvite('i/1')
    assert.equal(first.project_id, 'p1')
    assert.equal(replay.invite_id, first.invite_id)
    assert.equal(replay.project_id, first.project_id)
    assert.equal(replay.reused, true)
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'POST /api/v1/project-invites/i%2F1/accept',
        'POST /api/v1/project-invites/i%2F1/accept',
      ],
    )
    api.calls.forEach((call) => {
      assertHeaders(call)
      assert.equal(call.init?.body, '{}')
    })
  } finally {
    api.restore()
  }
})

test('user updates carry expected_version to the admin users endpoint', async () => {
  const data = {
    users: [{ user_id: 'u1', username: 'alice', company_role: 'admin', auth_version: 7 }],
  }
  const api = mockFetch([
    { data },
    { data: { user: { user_id: 'u1', username: 'alice', company_role: 'member', status: 'active' } } },
  ])
  try {
    const users = await listUsers()
    assert.equal(users[0]?.user_id, 'u1')
    const updated = await patchUser('u/1', { company_role: 'member', expected_version: 7 })
    assert.equal(updated.user_id, 'u1')
    assert.equal(api.calls[1]?.url, '/api/v1/admin/users/u%2F1')
    assert.equal(api.calls[1]?.init?.method, 'PATCH')
    assert.deepEqual(bodyOf(api.calls[1]), { company_role: 'member', expected_version: 7 })
    assertHeaders(api.calls[1])
  } finally {
    api.restore()
  }
})

test('a personal SuperAgent exposes no invite action', () => {
  const personal: Agent = {
    agent_id: 'a1',
    kind: 'super',
    name: '个人 SuperAgent',
    role_description: '',
    persona: '',
    avatar_url: null,
    model_mode: 'default',
    execution_config_ref: null,
    agent_revision: 1,
    deleted_at: null,
    created_at: '2026-12-09T00:00:00Z',
    updated_at: '2026-12-09T00:00:00Z',
    skills: [],
    connectors: [],
    current_session: null,
    is_personal: true,
    owner_user_id: 'u1',
  }
  const standard: Agent = { ...personal, agent_id: 'a2', kind: 'standard', is_personal: false }
  assert.equal(isPersonalAgent(personal, 'u1'), true)
  assert.equal(canInviteAgent(personal, 'u1'), false)
  assert.equal(canInviteAgent(standard, 'u1'), true)
})

test('a 401 response signals the app through the existing event', async () => {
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
      () => listProjects(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 401 &&
        error.code === 'UNAUTHORIZED' &&
        error.message === '登录已失效',
    )
    assert.deepEqual(events, [UNAUTHORIZED_EVENT])
  } finally {
    api.restore()
    globalThis.window = originalWindow
  }
})

test('malformed project responses become INVALID_RESPONSE', async () => {
  const api = mockFetch([{ data: { projects: 'oops' } }])
  try {
    await assert.rejects(
      () => listProjects(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.code === 'INVALID_RESPONSE' &&
        error.requestId === null &&
        describeError(error).includes('项目列表格式不正确'),
    )
  } finally {
    api.restore()
  }
})
