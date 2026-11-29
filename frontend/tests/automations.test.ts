/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  createAutomation,
  describeError,
  disableAutomation,
  enableAutomation,
  fetchAutomation,
  listAutomationRuns,
  listAutomationTemplates,
  listAutomations,
  previewAutomation,
  resolveAutomationOverlap,
  updateAutomation,
  type AutomationPayload,
} from '../src/api/automations.ts'

type Reply = {
  status?: number
  data?: unknown
  code?: string | null
  message?: string
  requestId?: string | null
  headers?: Record<string, string>
  fail?: unknown
}

function mockFetch(queue: Reply[]) {
  const calls: { url: string; init?: RequestInit }[] = []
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
      headers: { 'Content-Type': 'application/json', ...reply.headers },
    })
  }
  return {
    calls,
    restore: () => {
      globalThis.fetch = original
    },
  }
}

const payload: AutomationPayload = {
  name: '每日汇总',
  goal: '生成汇总',
  acceptance_criteria: ['包含链接'],
  input_template_id: null,
  type: 'once',
  timezone: 'Asia/Shanghai',
  run_at: '2026-01-01T01:00:00Z',
  cron: null,
}

test('the automation list is read from `data.automations`', async () => {
  const api = mockFetch([{ data: { automations: [{ automation_id: 'a' }] } }])
  const controller = new AbortController()
  try {
    const list = await listAutomations(controller.signal)
    assert.equal(list[0]?.automation_id, 'a')
    assert.equal(api.calls[0]?.url, '/api/v1/automations')
    assert.equal(api.calls[0]?.init?.signal, controller.signal)
  } finally {
    api.restore()
  }
})

test('a malformed automation list is an INVALID_RESPONSE', async () => {
  const api = mockFetch([{ data: {} }])
  try {
    await assert.rejects(
      () => listAutomations(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 200 &&
        error.code === 'INVALID_RESPONSE' &&
        error.requestId === null,
    )
  } finally {
    api.restore()
  }
})

test('creating an automation posts only the documented fields', async () => {
  const api = mockFetch([{ status: 201, data: { automation_id: 'new' } }])
  const withExtra = { ...payload, enabled: true, overlap_policy: 'skip' }
  try {
    const created = await createAutomation(withExtra)
    assert.equal(created.automation_id, 'new')
    const sent = JSON.parse(String(api.calls[0]?.init?.body))
    assert.deepEqual(Object.keys(sent).sort(), [
      'acceptance_criteria',
      'cron',
      'goal',
      'input_template_id',
      'name',
      'run_at',
      'timezone',
      'type',
    ])
    assert.equal(sent.enabled, undefined)
    assert.equal(sent.overlap_policy, undefined)
    assert.equal(sent.name, '每日汇总')
  } finally {
    api.restore()
  }
})

test('preview posts the schedule and returns UTC/local points', async () => {
  const api = mockFetch([
    {
      data: {
        timezone: 'Asia/Shanghai',
        upcoming: [{ utc: '2026-01-01T01:00:00Z', local: '2026-01-01T09:00:00+08:00' }],
      },
    },
  ])
  try {
    const result = await previewAutomation({ type: 'once', timezone: 'Asia/Shanghai', run_at: payload.run_at })
    assert.equal(result.upcoming[0]?.utc, '2026-01-01T01:00:00Z')
    assert.equal(api.calls[0]?.url, '/api/v1/automations/preview')
    assert.deepEqual(JSON.parse(String(api.calls[0]?.init?.body)), {
      type: 'once',
      timezone: 'Asia/Shanghai',
      run_at: '2026-01-01T01:00:00Z',
      cron: null,
    })
  } finally {
    api.restore()
  }
})

test('detail, update, enable and disable use their documented paths', async () => {
  const api = mockFetch([
    { data: { automation_id: 'a', upcoming: [], recent_runs: [] } },
    { data: { automation_id: 'a', revision: 2 } },
    { data: { automation_id: 'a', enabled: true } },
    { data: { automation_id: 'a', enabled: false } },
  ])
  try {
    const detail = await fetchAutomation('a')
    assert.deepEqual(detail.upcoming, [])
    await updateAutomation('a', payload)
    await enableAutomation('a')
    await disableAutomation('a')
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'GET /api/v1/automations/a',
        'PUT /api/v1/automations/a',
        'POST /api/v1/automations/a/enable',
        'POST /api/v1/automations/a/disable',
      ],
    )
  } finally {
    api.restore()
  }
})

test('history paging encodes ids and sends cursor and limit', async () => {
  const api = mockFetch([
    {
      data: {
        runs: [{ run_id: 'r1' }],
        next_cursor: 'next-cursor',
      },
    },
  ])
  try {
    const page = await listAutomationRuns('a b/c', 'prev-cursor', 7)
    assert.equal(page.runs[0]?.run_id, 'r1')
    assert.equal(page.next_cursor, 'next-cursor')
    const url = new URL(api.calls[0]?.url ?? '', 'http://localhost')
    assert.equal(url.pathname, '/api/v1/automations/a%20b%2Fc/runs')
    assert.equal(url.searchParams.get('cursor'), 'prev-cursor')
    assert.equal(url.searchParams.get('limit'), '7')
  } finally {
    api.restore()
  }
})

test('overlap resolution requires confirmed_stopped and sends the note', async () => {
  const api = mockFetch([{ data: { run_id: 'r/1', overlap_resolved_at: '2026-01-01T00:00:00Z' } }])
  try {
    const run = await resolveAutomationOverlap('a b', 'r/1', '人工核查后确认旧任务已停止')
    assert.equal(run.run_id, 'r/1')
    assert.equal(
      api.calls[0]?.url,
      '/api/v1/automations/a%20b/runs/r%2F1/resolve-overlap',
    )
    assert.deepEqual(JSON.parse(String(api.calls[0]?.init?.body)), {
      confirmed_stopped: true,
      resolution_note: '人工核查后确认旧任务已停止',
    })
  } finally {
    api.restore()
  }
})

test('templates are read from the existing input-templates endpoint', async () => {
  const api = mockFetch([{ data: { templates: [{ id: 't1', name: '模板', description: '说明' }] } }])
  try {
    assert.equal((await listAutomationTemplates())[0]?.id, 't1')
    assert.equal(api.calls[0]?.url, '/api/v1/input-templates')
  } finally {
    api.restore()
  }
})

test('an API refusal carries status, code and request id', async () => {
  const api = mockFetch([
    { status: 409, code: 'OVERLAP_UNRESOLVED', message: '需要先确认旧任务已停止' },
  ])
  try {
    await assert.rejects(
      () => resolveAutomationOverlap('a', 'r', '说明'),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 409 &&
        error.code === 'OVERLAP_UNRESOLVED' &&
        error.message === '需要先确认旧任务已停止' &&
        error.requestId === 'req-test',
    )
    assert.equal(describeError(new ChatApiError({ status: 409, code: 'X', message: '失败', requestId: 'req-1' })), '失败 [X]（请求标识 req-1）')
  } finally {
    api.restore()
  }
})

test('a non-JSON error falls back to HTTP code and X-Request-ID', async () => {
  const api = mockFetch([
    {
      status: 500,
      code: null,
      message: '服务内部错误',
      requestId: null,
      headers: { 'X-Request-ID': 'req-header' },
    },
  ])
  try {
    await assert.rejects(
      () => listAutomations(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 500 &&
        error.code === 'HTTP_500' &&
        error.requestId === 'req-header',
    )
  } finally {
    api.restore()
  }
})

test('network failures and aborts are reported distinctly', async () => {
  const api = mockFetch([
    { fail: new Error('boom') },
    { fail: new DOMException('Aborted', 'AbortError') },
  ])
  try {
    await assert.rejects(
      () => listAutomations(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 0 &&
        error.code === 'NETWORK_ERROR' &&
        error.message === '无法连接后端',
    )
    await assert.rejects(
      () => listAutomations(new AbortController().signal),
      (error: unknown) => error instanceof DOMException && error.name === 'AbortError',
    )
  } finally {
    api.restore()
  }
})
