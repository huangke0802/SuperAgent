/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { UNAUTHORIZED_EVENT } from '../src/api/chat.ts'
import {
  ChatApiError,
  createCandidate,
  createPrice,
  describeError,
  disableCandidate,
  enableCandidate,
  fetchAudit,
  fetchMyQuota,
  fetchUsage,
  listCandidates,
  listPrices,
  listQuotas,
  listReservations,
  listRules,
  patchCandidate,
  patchQuota,
  patchRule,
  reconcileReservation,
} from '../src/api/cost.ts'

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
        request_id: 'req-cost',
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

function queryOf(url: string): URLSearchParams {
  return new URL(url, 'http://localhost').searchParams
}

function assertHeaders(call: Call | undefined): void {
  assert.ok(call)
  assert.equal(call.init?.credentials, 'include')
  const headers = call.init?.headers as Record<string, string>
  assert.equal(headers.Accept, 'application/json')
  assert.equal(headers['Content-Type'], 'application/json')
  assert.equal(headers['X-Requested-With'], 'SuperAgent')
}

const candidate = {
  candidate_id: 'c/1',
  cli_id: 'claude',
  model_id: 'sonnet',
  enabled: true,
  tier: 'standard',
  task_types: ['chat', 'task'],
  priority: 10,
  supports_model_pin: true,
  data_scope: 'company',
  compatibility: { status: 'ok' },
}

test('candidates are read from data.candidates and enable/disable use fixed paths', async () => {
  const api = mockFetch([
    { data: { candidates: [candidate] } },
    { data: { candidate } },
    { data: { candidate: { ...candidate, enabled: false } } },
  ])
  try {
    const items = await listCandidates()
    assert.equal(items[0]?.candidate_id, 'c/1')
    assert.deepEqual(items[0]?.task_types, ['chat', 'task'])
    const enabled = await enableCandidate('c/1')
    assert.equal(enabled.enabled, true)
    const disabled = await disableCandidate('c/1')
    assert.equal(disabled.enabled, false)
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'GET /api/v1/cost/candidates',
        'POST /api/v1/cost/candidates/c%2F1/enable',
        'POST /api/v1/cost/candidates/c%2F1/disable',
      ],
    )
    assert.equal(api.calls[1]?.init?.body, '{}')
    api.calls.forEach((call) => assertHeaders(call))
  } finally {
    api.restore()
  }
})

test('candidate create and patch send documented fields', async () => {
  const api = mockFetch([
    { data: { candidate } },
    { data: { candidate: { ...candidate, priority: 20 } } },
  ])
  try {
    await createCandidate({
      cli_id: 'claude',
      model_id: 'sonnet',
      tier: 'standard',
      task_types: ['chat'],
      priority: 10,
      supports_model_pin: true,
      data_scope: 'company',
    })
    await patchCandidate('c/1', { priority: 20 })
    assert.equal(api.calls[0]?.url, '/api/v1/cost/candidates')
    assert.equal(api.calls[0]?.init?.method, 'POST')
    assert.deepEqual(bodyOf(api.calls[0]), {
      cli_id: 'claude',
      model_id: 'sonnet',
      tier: 'standard',
      task_types: ['chat'],
      priority: 10,
      supports_model_pin: true,
      data_scope: 'company',
    })
    assert.equal(api.calls[1]?.url, '/api/v1/cost/candidates/c%2F1')
    assert.equal(api.calls[1]?.init?.method, 'PATCH')
    assert.deepEqual(bodyOf(api.calls[1]), { priority: 20 })
  } finally {
    api.restore()
  }
})

test('price history filters by encoded candidate_id and creation posts a price version', async () => {
  const price = {
    price_id: 'pr/1',
    candidate_id: 'c/1',
    currency: 'CNY',
    input_price: 1.5,
    output_price: 3,
    cache_price: null,
    unit: '1M tokens',
    effective_at: '2026-12-01',
    version: 2,
    source: 'manual',
  }
  const api = mockFetch([{ data: { prices: [price] } }, { data: { price } }])
  try {
    const prices = await listPrices('c/1')
    assert.equal(prices[0]?.price_id, 'pr/1')
    assert.equal(prices[0]?.cache_price, null)
    await createPrice({
      candidate_id: 'c/1',
      currency: 'CNY',
      input_price: 1.5,
      output_price: 3,
      cache_price: null,
      unit: '1M tokens',
      effective_at: '2026-12-01',
      source: 'manual',
    })
    assert.equal(api.calls[0]?.url, '/api/v1/cost/prices?candidate_id=c%2F1')
    assert.equal(api.calls[1]?.url, '/api/v1/cost/prices')
    assert.deepEqual(bodyOf(api.calls[1]), {
      candidate_id: 'c/1',
      currency: 'CNY',
      input_price: 1.5,
      output_price: 3,
      cache_price: null,
      unit: '1M tokens',
      effective_at: '2026-12-01',
      source: 'manual',
    })
  } finally {
    api.restore()
  }
})

test('rules and quotas use encoded resource ids and preserve explicit zero', async () => {
  const quota = {
    user_id: 'u/1',
    period_start: '2026-12-01',
    period_end: '2026-12-31',
    timezone: 'Asia/Shanghai',
    monthly_limit: 0,
    unlimited: false,
    settled_tokens: 10,
    reserved_tokens: 2,
    overage: false,
  }
  const api = mockFetch([
    { data: { rules: [{ task_type: 'chat', candidate_ids: ['c/1'] }] } },
    { data: { rule: { task_type: 'chat/task', strategy: 'cheapest' } } },
    { data: { quotas: [quota] } },
    { data: { quota } },
    { data: { quota } },
  ])
  try {
    const rules = await listRules()
    assert.equal(rules[0]?.task_type, 'chat')
    await patchRule('chat/task', { strategy: 'cheapest' })
    const quotas = await listQuotas()
    assert.equal(quotas[0]?.monthly_limit, 0)
    await patchQuota('u/1', { monthly_limit: 0, unlimited: false })
    const mine = await fetchMyQuota()
    assert.equal(mine.user_id, 'u/1')
    assert.equal(api.calls[1]?.url, '/api/v1/cost/rules/chat%2Ftask')
    assert.equal(api.calls[1]?.init?.method, 'PATCH')
    assert.deepEqual(bodyOf(api.calls[1]), { strategy: 'cheapest' })
    assert.equal(api.calls[3]?.url, '/api/v1/cost/quotas/u%2F1')
    assert.deepEqual(bodyOf(api.calls[3]), { monthly_limit: 0, unlimited: false })
    assert.equal(api.calls[4]?.url, '/api/v1/cost/quotas/me')
  } finally {
    api.restore()
  }
})

test('reservation reconciliation posts the action, evidence and idempotency key', async () => {
  const reservation = {
    reservation_id: 'r/1',
    run_kind: 'chat',
    platform_run_id: 'run/1',
    user_id: 'u1',
    reserved_tokens: 100,
    status: 'settled',
    settled_tokens: 90,
    reason: '供应商终态',
  }
  const api = mockFetch([{ data: { reservations: [reservation] } }, { data: { reservation } }])
  try {
    const reservations = await listReservations()
    assert.equal(reservations[0]?.status, 'settled')
    await reconcileReservation('r/1', {
      action: 'settle',
      reason: '供应商终态',
      settled_tokens: 90,
      reservation_version: 3,
      request_id: 'req-idempotent',
    })
    assert.equal(api.calls[1]?.url, '/api/v1/cost/reservations/r%2F1/reconcile')
    assert.equal(api.calls[1]?.init?.method, 'POST')
    assert.deepEqual(bodyOf(api.calls[1]), {
      action: 'settle',
      reason: '供应商终态',
      settled_tokens: 90,
      reservation_version: 3,
      request_id: 'req-idempotent',
    })
  } finally {
    api.restore()
  }
})

test('usage filters are encoded and excessive ranges are rejected', async () => {
  const api = mockFetch([{ data: { usage: [{ usage_id: 'u1', total_tokens: 12 }], unknown_count: 0 } }])
  try {
    const result = await fetchUsage({
      user_id: 'u 1',
      project_id: 'p/1',
      agent_id: 'a/1',
      model: 'claude/sonnet',
      from: '2026-12-01',
      to: '2026-12-09',
    })
    assert.equal(result.usage[0]?.total_tokens, 12)
    assert.equal(api.calls[0]?.url?.startsWith('/api/v1/cost/usage?'), true)
    const query = queryOf(api.calls[0]?.url ?? '')
    assert.equal(query.get('user_id'), 'u 1')
    assert.equal(query.get('project_id'), 'p/1')
    assert.equal(query.get('agent_id'), 'a/1')
    assert.equal(query.get('model'), 'claude/sonnet')
    assert.equal(query.get('from'), '2026-12-01')
    assert.equal(query.get('to'), '2026-12-09')
    await assert.rejects(
      async () => fetchUsage({ from: '2026-01-01', to: '2027-12-31' }),
      (error: unknown) =>
        error instanceof ChatApiError && error.code === 'INVALID_QUERY' && error.status === 400,
    )
    assert.equal(api.calls.length, 1)
  } finally {
    api.restore()
  }
})

test('audit query uses the documented filters and rejects malformed events', async () => {
  const event = {
    event_id: 'e/1',
    actor: 'u/1',
    action: 'COST_QUOTA_UPDATE',
    object_type: 'quota',
    object_id: 'u/2',
    result: 'success',
    created_at: '2026-12-09T00:00:00Z',
    request_id: 'req/1',
    detail: { monthly_limit: 1000 },
  }
  const api = mockFetch([{ data: { events: [event] } }, { data: { events: 'oops' } }])
  try {
    const events = await fetchAudit({
      action: 'COST_QUOTA_UPDATE',
      actor: 'u/1',
      from: '2026-12-01',
      to: '2026-12-09',
    })
    assert.equal(events[0]?.event_id, 'e/1')
    assert.equal(api.calls[0]?.url?.startsWith('/api/v1/cost/audit?'), true)
    const query = queryOf(api.calls[0]?.url ?? '')
    assert.equal(query.get('action'), 'COST_QUOTA_UPDATE')
    assert.equal(query.get('actor'), 'u/1')
    assert.equal(query.get('from'), '2026-12-01')
    assert.equal(query.get('to'), '2026-12-09')
    await assert.rejects(
      () => fetchAudit(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.code === 'INVALID_RESPONSE' &&
        error.requestId === null &&
        describeError(error).includes('审计列表格式不正确'),
    )
  } finally {
    api.restore()
  }
})

test('business error codes are preserved and a 401 signals the app', async () => {
  const events: string[] = []
  const originalWindow = globalThis.window
  globalThis.window = {
    dispatchEvent: (event: Event) => {
      events.push(event.type)
      return true
    },
  } as unknown as Window & typeof globalThis
  const api = mockFetch([
    { status: 409, code: 'QUOTA_EXCEEDED', message: '额度不足' },
    { status: 401, code: 'UNAUTHORIZED', message: '登录已失效' },
  ])
  try {
    await assert.rejects(
      () => patchQuota('u/1', { monthly_limit: 1 }),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 409 &&
        error.code === 'QUOTA_EXCEEDED' &&
        error.message === '额度不足' &&
        error.requestId === 'req-cost',
    )
    await assert.rejects(
      () => listCandidates(),
      (error: unknown) => error instanceof ChatApiError && error.status === 401,
    )
    assert.deepEqual(events, [UNAUTHORIZED_EVENT])
  } finally {
    api.restore()
    globalThis.window = originalWindow
  }
})
