/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  cancelTask,
  createTask,
  fetchEvents,
  fetchTask,
  listArtifacts,
  listTasks,
  reviewTask,
} from '../src/api/tasks.ts'

type Reply = { status?: number; data?: unknown; code?: string; message?: string }

function mockFetch(queue: Reply[]) {
  const calls: { url: string; init?: RequestInit }[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = queue.shift() ?? { status: 200, data: {} }
    const body = JSON.stringify({
      code: reply.code ?? 'OK',
      message: reply.message ?? '',
      data: reply.data ?? {},
      request_id: 'req-test',
    })
    return new Response(body, {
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

test('the task list is read from `data.tasks`', async () => {
  const api = mockFetch([{ data: { tasks: [{ task_id: 'a', title: 'A', status: 'queued' }] } }])
  try {
    assert.equal((await listTasks())[0]?.task_id, 'a')
    assert.equal(api.calls[0]?.url, '/api/v1/tasks')
  } finally {
    api.restore()
  }
})

test('creating a task posts only the documented fields', async () => {
  const api = mockFetch([
    { status: 201, data: { task_id: 'new', status: 'queued', created_at: '2026-01-01T00:00:00Z' } },
  ])
  try {
    const created = await createTask({
      goal: '目标',
      acceptance_criteria: ['第一条'],
      input_template_id: null,
    })
    assert.equal(created.task_id, 'new')
    const sent = JSON.parse(String(api.calls[0]?.init?.body))
    assert.deepEqual(Object.keys(sent).sort(), [
      'acceptance_criteria',
      'goal',
      'input_template_id',
    ])
    assert.equal(sent.workspace, undefined)
  } finally {
    api.restore()
  }
})

test('event paging sends the cursor and returns both cursors', async () => {
  const api = mockFetch([
    {
      data: {
        events: [{ sequence: 3, type: 'output', content: '输出', created_at: null, truncated: false }],
        next_cursor: null,
        last_cursor: 'YWJjOjM',
      },
    },
  ])
  try {
    const page = await fetchEvents('abc', 'YWJjOjI', 25)
    assert.equal(page.events[0]?.sequence, 3)
    assert.equal(page.last_cursor, 'YWJjOjM')
    const url = new URL(api.calls[0]?.url ?? '', 'http://localhost')
    assert.equal(url.pathname, '/api/v1/tasks/abc/events')
    assert.equal(url.searchParams.get('cursor'), 'YWJjOjI')
    assert.equal(url.searchParams.get('limit'), '25')
  } finally {
    api.restore()
  }
})

test('detail, stop, artifacts and review use their documented paths', async () => {
  const api = mockFetch([
    { data: { task_id: 'a', status: 'running', run: null } },
    { data: { task_id: 'a', accepted: true, status: 'running', stop_requested: true } },
    { data: { artifacts: [] } },
    { data: { task_id: 'a', review_status: 'accepted', reviewer: 'self', reviewed_at: null, review_comment: null } },
  ])
  try {
    await fetchTask('a')
    await cancelTask('a')
    await listArtifacts('a')
    await reviewTask('a', 'accepted', '已核对')
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'GET /api/v1/tasks/a',
        'POST /api/v1/tasks/a/cancel',
        'GET /api/v1/tasks/a/artifacts',
        'POST /api/v1/tasks/a/review',
      ],
    )
    assert.equal(JSON.parse(String(api.calls[3]?.init?.body)).status, 'accepted')
  } finally {
    api.restore()
  }
})

test('an API refusal is an error with its HTTP status and code', async () => {
  const api = mockFetch([{ status: 409, code: 'REVIEW_NOT_ALLOWED', message: '运行结束且清理确认后才能审阅' }])
  try {
    await assert.rejects(
      () => reviewTask('a', 'accepted', null),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 409 &&
        error.code === 'REVIEW_NOT_ALLOWED' &&
        error.requestId === 'req-test',
    )
  } finally {
    api.restore()
  }
})
