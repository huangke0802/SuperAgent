/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { UNAUTHORIZED_EVENT } from '../src/api/chat.ts'
import {
  ChatApiError,
  confirmProposal,
  describeError,
  listAdvancements,
  listEvents,
  listProposals,
  listWorkItems,
  resolveTodo,
} from '../src/api/inbox.ts'

type Reply = {
  status?: number
  code?: string | null
  message?: string
  data?: unknown
  requestId?: string | null
}

type Call = { url: string; init?: RequestInit }

function mockFetch(queue: Reply[]) {
  const calls: Call[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = queue.shift() ?? { status: 200, data: {} }
    const body: Record<string, unknown> = {
      code: reply.code === undefined ? 'OK' : reply.code,
      message: reply.message ?? '',
      data: reply.data ?? {},
    }
    if (reply.requestId !== null) body.request_id = reply.requestId ?? 'req-test'
    return new Response(JSON.stringify(body), {
      status: reply.status ?? 200,
      headers: { 'Content-Type': 'application/json' },
    })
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

test('work items and events are read from their documented arrays', async () => {
  const api = mockFetch([
    { data: { work_items: [{ work_item_id: 'w1', kind: 'human_todo', status: 'open' }] } },
    { data: { events: [{ event_id: 'e1', priority: 'P1', triage_reason: '定向 @' }] } },
  ])
  try {
    const [items, messages] = await Promise.all([listWorkItems(), listEvents()])
    assert.equal(items[0]?.work_item_id, 'w1')
    assert.equal(messages[0]?.event_id, 'e1')
    assert.equal(messages[0]?.priority, 'P1')
    assert.deepEqual(api.calls.map((call) => call.url), [
      '/api/v1/inbox/work-items',
      '/api/v1/inbox/events',
    ])
    api.calls.forEach((call) => assertHeaders(call))
  } finally {
    api.restore()
  }
})

test('confirming a proposal posts an empty body and a replay returns the same task', async () => {
  const confirmation = {
    proposal_id: 'p1',
    task_id: 't1',
    task_status: 'queued',
    consumed_at: '2026-12-09T00:00:00.000Z',
    reused: false,
  }
  const api = mockFetch([{ data: confirmation }, { data: { ...confirmation, reused: true } }])
  try {
    const first = await confirmProposal('p/1')
    const replay = await confirmProposal('p/1')
    assert.equal(first.task_id, 't1')
    assert.equal(replay.task_id, first.task_id)
    assert.equal(replay.reused, true)
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'POST /api/v1/inbox/proposals/p%2F1/confirm',
        'POST /api/v1/inbox/proposals/p%2F1/confirm',
      ],
    )
    api.calls.forEach((call) => {
      assertHeaders(call)
      assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('resolving a todo sends status, expected_version and request_id only', async () => {
  const payload = { status: 'done', expected_version: 3, request_id: 'req-idempotent' }
  const api = mockFetch([{ data: { id: 'w1', status: 'done', version: 4 } }])
  try {
    const resolved = await resolveTodo('w/1', payload)
    assert.equal(resolved.id, 'w1')
    assert.equal(resolved.status, 'done')
    assert.equal(resolved.version, 4)
    assert.equal(api.calls[0]?.url, '/api/v1/inbox/todos/w%2F1/resolve')
    assert.equal(api.calls[0]?.init?.method, 'POST')
    assert.deepEqual(bodyOf(api.calls[0]), payload)
    assert.deepEqual(Object.keys(bodyOf(api.calls[0]) ?? {}).sort(), [
      'expected_version',
      'request_id',
      'status',
    ])
    assertHeaders(api.calls[0])
  } finally {
    api.restore()
  }
})

test('malformed list responses become INVALID_RESPONSE', async () => {
  const api = mockFetch([{ data: { work_items: 'oops' } }, { data: { proposals: {} } }])
  try {
    await assert.rejects(
      () => listWorkItems(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.code === 'INVALID_RESPONSE' &&
        error.requestId === null &&
        describeError(error).includes('工作项列表格式不正确'),
    )
    await assert.rejects(
      () => listProposals(),
      (error: unknown) => error instanceof ChatApiError && error.code === 'INVALID_RESPONSE',
    )
  } finally {
    api.restore()
  }
})

test('advancement history validates its array field', async () => {
  const api = mockFetch([
    {
      data: {
        task_id: 't1',
        advancements: [{ advancement_id: 'a1', action: 'answer', status: 'applied' }],
      },
    },
  ])
  try {
    const history = await listAdvancements('t/1')
    assert.equal(history[0]?.advancement_id, 'a1')
    assert.equal(api.calls[0]?.url, '/api/v1/inbox/tasks/t%2F1/advancements')
    assertHeaders(api.calls[0])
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
      () => listWorkItems(),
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
