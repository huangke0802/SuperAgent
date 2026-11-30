/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { ChatApiError, UNAUTHORIZED_EVENT, describeError, type StreamEvent } from '../src/api/chat.ts'
import { cancelDraft, confirmDraft, continueDraft, listDrafts } from '../src/api/taskDrafts.ts'

type Reply = {
  status?: number
  code?: string | null
  message?: string
  data?: unknown
  requestId?: string | null
  headers?: Record<string, string>
  fail?: unknown
  stream?: string
  chunks?: number
}

type Call = { url: string; init?: RequestInit }

const encoder = new TextEncoder()

function split(text: string, parts: number): Uint8Array[] {
  const bytes = encoder.encode(text)
  const size = Math.max(1, Math.ceil(bytes.length / parts))
  const chunks: Uint8Array[] = []
  for (let index = 0; index < bytes.length; index += size) {
    chunks.push(bytes.slice(index, index + size))
  }
  return chunks
}

function streamBody(text: string, chunks: number): ReadableStream<Uint8Array> {
  const parts = split(text, chunks)
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const part of parts) controller.enqueue(part)
      controller.close()
    },
  })
}

function mockFetch(queue: Reply[]) {
  const calls: Call[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    const reply = queue.shift() ?? { status: 200, data: {} }
    if ('fail' in reply) throw reply.fail
    if (reply.stream !== undefined) {
      return new Response(streamBody(reply.stream, reply.chunks ?? 5), {
        status: reply.status ?? 200,
        headers: {
          'content-type': 'text/event-stream; charset=utf-8',
          ...reply.headers,
        },
      })
    }
    const body: Record<string, unknown> = {
      code: reply.code === undefined ? 'OK' : reply.code,
      message: reply.message ?? '',
      data: reply.data ?? {},
    }
    if (reply.requestId !== null) body.request_id = reply.requestId ?? 'req-test'
    return new Response(JSON.stringify(body), {
      status: reply.status ?? 200,
      headers: { 'content-type': 'application/json', ...reply.headers },
    })
  }
  return {
    calls,
    restore: () => {
      globalThis.fetch = original
    },
  }
}

function assertHeaders(call: Call | undefined, accept: string): void {
  assert.ok(call)
  assert.equal(call.init?.credentials, 'include')
  const headers = call.init?.headers as Record<string, string>
  assert.equal(headers.Accept, accept)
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

const draft = {
  draft_id: 'd/1',
  title: '整理季度报告',
  goal: '汇总数据并生成报告',
  acceptance_criteria: ['包含图表', '注明数据来源'],
  input_template_id: 'tmpl-1',
  status: 'pending',
  expires_at: '2026-12-01T00:00:00Z',
  task_id: null,
}

test('listDrafts reads the session-scoped drafts array with encoded ids', async () => {
  const api = mockFetch([{ data: { drafts: [draft] } }])
  const controller = new AbortController()
  try {
    const loaded = await listDrafts('s/1', controller.signal)
    assert.deepEqual(loaded, [draft])
    assert.deepEqual(callsOf(api), ['GET /api/v1/chat/sessions/s%2F1/task-drafts'])
    assertHeaders(api.calls[0], 'application/json')
    assert.equal(api.calls[0]?.init?.signal, controller.signal)
    assert.equal(bodyOf(api.calls[0]), undefined)
  } finally {
    api.restore()
  }
})

test('confirm and cancel post an empty body and return the updated draft', async () => {
  const api = mockFetch([
    { data: { ...draft, status: 'confirmed' } },
    { data: { ...draft, status: 'cancelled' } },
  ])
  try {
    const confirmed = await confirmDraft('s/1', 'd/1')
    const cancelled = await cancelDraft('s/1', 'd/1')
    assert.equal(confirmed.status, 'confirmed')
    assert.equal(cancelled.status, 'cancelled')
    assert.deepEqual(callsOf(api), [
      'POST /api/v1/chat/sessions/s%2F1/task-drafts/d%2F1/confirm',
      'POST /api/v1/chat/sessions/s%2F1/task-drafts/d%2F1/cancel',
    ])
    api.calls.forEach((call) => {
      assertHeaders(call, 'application/json')
      assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('continueDraft streams the chat event codes from the continue endpoint', async () => {
  const eventStream =
    'event: accepted\ndata: {"sequence":1,"run_id":"r1","data":{}}\n\n' +
    'event: started\ndata: {"sequence":2,"run_id":"r1","data":{}}\n\n' +
    ': keep-alive\n\n' +
    'event: output\ndata: {"sequence":3,"run_id":"r1","data":{"text":"继续创建"}}\n\n' +
    'event: error\ndata: {"sequence":4,"run_id":"r1","data":{"code":"DRAFT_NOT_READY","message":"草案尚未就绪"}}\n\n' +
    'event: finished\ndata: {"sequence":5,"run_id":"r1","data":{"status":"succeeded","saved":true,"truncated":false}}\n\n'
  const api = mockFetch([{ stream: eventStream, chunks: 13 }])
  const controller = new AbortController()
  const seen: StreamEvent[] = []
  try {
    const outcome = await continueDraft('s/1', 'd/1', controller.signal, (event) => seen.push(event))
    assert.deepEqual(outcome, { kind: 'finished', status: 'succeeded', saved: true, truncated: false })
    assert.deepEqual(
      seen.map((event) => event.event),
      ['accepted', 'started', 'output', 'error', 'finished'],
    )
    assert.equal(seen[2]?.data.text, '继续创建')
    assert.equal(seen[3]?.data.code, 'DRAFT_NOT_READY')
    assert.deepEqual(callsOf(api), ['POST /api/v1/chat/sessions/s%2F1/task-drafts/d%2F1/continue'])
    assertHeaders(api.calls[0], 'text/event-stream')
    assert.deepEqual(bodyOf(api.calls[0]), {})
    assert.equal(api.calls[0]?.init?.signal, controller.signal)
  } finally {
    api.restore()
  }
})

test('a plain JSON refusal is a ChatApiError that describeError can explain', async () => {
  const api = mockFetch([
    { status: 409, code: 'draft_consumed', message: '草案已被使用', requestId: 'req-draft' },
  ])
  try {
    await assert.rejects(
      continueDraft('s/1', 'd/1', new AbortController().signal, () => undefined),
      (error: unknown) => {
        assert.ok(error instanceof ChatApiError)
        assert.equal(error.status, 409)
        assert.equal(error.code, 'draft_consumed')
        assert.equal(describeError(error), '草案已被使用 [draft_consumed]（请求标识 req-draft）')
        return true
      },
    )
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
      () => listDrafts('s1'),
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

test('a malformed drafts list and a network failure are reported as ChatApiError', async () => {
  const api = mockFetch([{ data: { drafts: 'oops' } }, { fail: new Error('offline') }])
  try {
    await assert.rejects(
      () => listDrafts('s1'),
      (error: unknown) => error instanceof ChatApiError && error.code === 'INVALID_RESPONSE',
    )
    await assert.rejects(
      () => listDrafts('s1'),
      (error: unknown) => error instanceof ChatApiError && error.code === 'NETWORK_ERROR',
    )
  } finally {
    api.restore()
  }
})
