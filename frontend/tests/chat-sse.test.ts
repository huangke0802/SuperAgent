/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  type SseEvent,
  type StreamEvent,
  archiveSession,
  createSseParser,
  deleteSession,
  describeError,
  fetchMessages,
  fetchTrace,
  listSessions,
  renameSession,
  requestStop,
  sendMessage,
} from '../src/api/chat.ts'

type Parsed = { events: SseEvent[]; comments: number }

function parse(chunks: Array<Uint8Array | string>): Parsed & { events: SseEvent[] } {
  const events: SseEvent[] = []
  let comments = 0
  const parser = createSseParser((event) => {
    events.push(event)
  })
  for (const chunk of chunks) {
    parser.feed(typeof chunk === 'string' ? new TextEncoder().encode(chunk) : chunk)
  }
  parser.finish()
  comments = parser.stats.comments
  return { events, comments }
}

const encoder = new TextEncoder()

function bytes(text: string): Uint8Array {
  return encoder.encode(text)
}

/** Split a string's UTF-8 bytes into n roughly equal chunks. */
function split(text: string, parts: number): Uint8Array[] {
  const all = bytes(text)
  const size = Math.max(1, Math.ceil(all.length / parts))
  const chunks: Uint8Array[] = []
  for (let index = 0; index < all.length; index += size) {
    chunks.push(all.slice(index, index + size))
  }
  return chunks
}

test('a multi-byte character split across chunks is reassembled', () => {
  // "学" is E5 AD A6: cut in the middle of the character.
  const whole = bytes('event: output\ndata: {"text":"学"}\n\n')
  const cut = whole.findIndex((_, index) => index === 17)
  const events = parse([whole.slice(0, cut), whole.slice(cut)]).events
  assert.deepEqual(events, [{ event: 'output', data: '{"text":"学"}', id: null }])
  assert.equal(JSON.parse(events[0]!.data).text, '学')
})

test('every possible two-way split of a stream produces the same events', () => {
  const text = 'event: output\r\ndata: {"text":"学习"}\r\n\r\nevent: finished\ndata: {}\n\n'
  const expected = parse([text]).events
  assert.equal(expected.length, 2)
  const all = bytes(text)
  for (let cut = 0; cut <= all.length; cut += 1) {
    const actual = parse([all.slice(0, cut), all.slice(cut)]).events
    assert.deepEqual(actual, expected, `split at byte ${cut}`)
  }
})

test('many small chunks, one byte at a time', () => {
  const text = ': keep-alive\n\nevent: a\ndata: 1\n\nevent: b\ndata: 2\n\n'
  const all = bytes(text)
  const chunks = Array.from(all, (byte) => Uint8Array.of(byte))
  const result = parse(chunks)
  assert.deepEqual(
    result.events.map((event) => event.event),
    ['a', 'b'],
  )
  assert.equal(result.comments, 1)
})

test('a blank line split across chunks does not end the event early', () => {
  // The frame ends with "\n\n": one newline ends the data line, the next ends the event.
  const events = parse(['event: output\ndata: {"text":"x"}\n', '\nevent: done\ndata: {}\n\n']).events
  assert.deepEqual(
    events.map((event) => event.event),
    ['output', 'done'],
  )
})

test('CRLF, LF and lone CR line endings are all accepted', () => {
  const crlf = parse(['event: a\r\ndata: 1\r\n\r\n']).events
  const lf = parse(['event: a\ndata: 1\n\n']).events
  const cr = parse(['event: a\rdata: 1\r\r']).events
  assert.deepEqual(crlf, lf)
  assert.deepEqual(cr, lf)
})

test('multi-line data is joined with newlines; comments are skipped', () => {
  const events = parse([
    ': first comment\n',
    ': second comment\n',
    'event: message\n',
    'data: line one\n',
    'data: line two\n',
    '\n',
  ]).events
  assert.deepEqual(events, [{ event: 'message', data: 'line one\nline two', id: null }])
})

test('several events coalesced into one chunk arrive in order', () => {
  const events = parse([
    'event: accepted\ndata: {"sequence":1}\n\n' +
      'event: started\ndata: {"sequence":2}\n\n' +
      'event: finished\ndata: {"sequence":3}\n\n',
  ]).events
  assert.deepEqual(
    events.map((event) => JSON.parse(event.data).sequence),
    [1, 2, 3],
  )
})

test('comment heartbeats keep the connection visibly alive without events', () => {
  const result = parse([': keep-alive\n\n', ': keep-alive\n\n', 'event: output\ndata: {}\n\n'])
  assert.equal(result.comments, 2)
  assert.equal(result.events.length, 1)
})

test('id is tracked and inherited by later events', () => {
  const events = parse(['id: 7\nevent: a\ndata: 1\n\n', 'event: b\ndata: 2\n\n']).events
  assert.deepEqual(
    events.map((event) => event.id),
    ['7', '7'],
  )
})

test('a frame without a trailing blank line is flushed at the end of the stream', () => {
  assert.deepEqual(parse(['event: output\ndata: {"text":"tail"}\n']).events, [
    { event: 'output', data: '{"text":"tail"}', id: null },
  ])
})

test('a long stream stays correct when chunks split lines and characters at random', () => {
  const frames = Array.from({ length: 200 }, (_, index) => `event: output\ndata: {"n":${index},"t":"测试"}\n\n`).join(
    '',
  )
  const expected = parse([frames]).events.length
  for (const parts of [3, 7, 50, 997]) {
    assert.equal(parse(split(frames, parts)).events.length, expected, `parts=${parts}`)
  }
})

// ---------------------------------------------------------------------------
// sendMessage over a fake fetch
// ---------------------------------------------------------------------------

function fakeFetch(body: string, init?: { status?: number; contentType?: string; chunks?: number }) {
  const chunks = split(body, init?.chunks ?? 5)
  let cancelled = false
  const fetchMock = async (): Promise<Response> => {
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk)
        controller.close()
      },
      cancel() {
        cancelled = true
      },
    })
    return new Response(stream, {
      status: init?.status ?? 200,
      headers: { 'content-type': init?.contentType ?? 'text/event-stream; charset=utf-8' },
    })
  }
  return { fetchMock, wasCancelled: () => cancelled }
}

test('sendMessage reports finished and delivers events in order', async () => {
  const body =
    'event: accepted\ndata: {"sequence":1,"run_id":"r1","data":{}}\n\n' +
    'event: started\ndata: {"sequence":2,"run_id":"r1","data":{}}\n\n' +
    ': keep-alive\n\n' +
    'event: output\ndata: {"sequence":3,"run_id":"r1","data":{"text":"你好","truncated":false}}\n\n' +
    'event: finished\ndata: {"sequence":4,"run_id":"r1","data":{"status":"succeeded","saved":true,"truncated":false}}\n\n'
  const { fetchMock } = fakeFetch(body, { chunks: 11 })
  const original = globalThis.fetch
  globalThis.fetch = fetchMock as typeof fetch
  try {
    const seen: StreamEvent[] = []
    const outcome = await sendMessage('s1', '你好', new AbortController().signal, (event) => {
      seen.push(event)
    })
    assert.deepEqual(outcome, { kind: 'finished', status: 'succeeded', saved: true, truncated: false })
    assert.deepEqual(seen.map((event) => event.event), ['accepted', 'started', 'output', 'finished'])
    assert.equal(seen[2]!.data.text, '你好')
    assert.equal(seen[0]!.run_id, 'r1')
  } finally {
    globalThis.fetch = original
  }
})

test('a stream that ends without finished is reported as closed', async () => {
  const body = 'event: accepted\ndata: {"sequence":1,"data":{}}\n\nevent: started\ndata: {"sequence":2,"data":{}}\n\n'
  const { fetchMock } = fakeFetch(body)
  const original = globalThis.fetch
  globalThis.fetch = fetchMock as typeof fetch
  try {
    const outcome = await sendMessage('s1', 'x', new AbortController().signal, () => undefined)
    assert.deepEqual(outcome, { kind: 'closed' })
  } finally {
    globalThis.fetch = original
  }
})

test('a plain JSON error response becomes ChatApiError with code and request id', async () => {
  const original = globalThis.fetch
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({
        code: 'SESSION_RUNNING',
        message: '会话正在生成回复，请等待结束或先停止',
        data: {},
        request_id: 'req-42',
      }),
      { status: 409, headers: { 'content-type': 'application/json' } },
    )) as typeof fetch
  try {
    await assert.rejects(sendMessage('s1', 'x', new AbortController().signal, () => undefined), (error: unknown) => {
      assert.ok(error instanceof ChatApiError)
      assert.equal(error.status, 409)
      assert.equal(error.code, 'SESSION_RUNNING')
      assert.equal(error.requestId, 'req-42')
      return true
    })
  } finally {
    globalThis.fetch = original
  }
})

test('a network failure is reported, not thrown as a raw TypeError', async () => {
  const original = globalThis.fetch
  globalThis.fetch = (async () => {
    throw new TypeError('Failed to fetch')
  }) as typeof fetch
  try {
    await assert.rejects(
      sendMessage('s1', 'x', new AbortController().signal, () => undefined),
      (error: unknown) => error instanceof ChatApiError && error.code === 'NETWORK_ERROR',
    )
  } finally {
    globalThis.fetch = original
  }
})

test('aborting unsubscribes without reporting a failure', async () => {
  const body = 'event: accepted\ndata: {"sequence":1,"data":{}}\n\n'
  const original = globalThis.fetch
  // A real fetch honours the signal: it never starts and rejects with AbortError.
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    init?.signal?.throwIfAborted()
    return fakeFetch(body, { chunks: 1 }).fetchMock()
  }) as typeof fetch
  const controller = new AbortController()
  controller.abort()
  try {
    const outcome = await sendMessage('s1', 'x', controller.signal, () => undefined)
    assert.equal(outcome.kind, 'aborted')
  } finally {
    globalThis.fetch = original
  }
})

test('aborting in the middle of a stream keeps the events already received', async () => {
  const body =
    'event: accepted\ndata: {"sequence":1,"data":{}}\n\n' +
    'event: started\ndata: {"sequence":2,"data":{}}\n\n' +
    'event: finished\ndata: {"sequence":3,"data":{"status":"succeeded","saved":true}}\n\n'
  const chunks = split(body, 3)
  const delivered: number[] = []
  let timerCleared = false
  const original = globalThis.fetch
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    const signal = init?.signal ?? null
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(chunks.shift())
        delivered.push(1)
        // The rest would arrive later; the page is closed before that.
        const timer = setInterval(() => {
          if (chunks.length > 0) {
            controller.enqueue(chunks.shift())
            delivered.push(1)
          }
        }, 5)
        signal?.addEventListener('abort', () => {
          clearInterval(timer)
          timerCleared = true
          controller.error(new DOMException('The user aborted a request.', 'AbortError'))
        })
      },
    })
    return new Response(stream, { headers: { 'content-type': 'text/event-stream' } })
  }) as typeof fetch
  const controller = new AbortController()
  try {
    const seen: string[] = []
    const outcome = await sendMessage('s1', 'x', controller.signal, (event) => {
      seen.push(event.event)
      if (event.event === 'accepted') controller.abort() // the user switched chat
    })
    assert.equal(outcome.kind, 'aborted')
    assert.deepEqual(seen, ['accepted'])
    // Unsubscribed for real: the source stops delivering and nothing more is read.
    assert.equal(timerCleared, true)
    await new Promise((resolve) => setTimeout(resolve, 30))
    assert.equal(delivered.length, 1)
  } finally {
    globalThis.fetch = original
  }
})

test('a 200 response that is not an event stream is reported as invalid', async () => {
  const { fetchMock } = fakeFetch('<html>proxy error</html>', {
    contentType: 'text/html',
    chunks: 1,
  })
  const original = globalThis.fetch
  globalThis.fetch = fetchMock as typeof fetch
  try {
    const outcome = await sendMessage('s1', 'x', new AbortController().signal, () => undefined)
    assert.equal(outcome.kind, 'invalid')
  } finally {
    globalThis.fetch = original
  }
})

test('a gateway error page is an error with its HTTP status, never parsed as events', async () => {
  const { fetchMock } = fakeFetch('<html>502 Bad Gateway</html>', {
    status: 502,
    contentType: 'text/html',
    chunks: 1,
  })
  const original = globalThis.fetch
  globalThis.fetch = fetchMock as typeof fetch
  try {
    await assert.rejects(
      sendMessage('s1', 'x', new AbortController().signal, () => undefined),
      (error: unknown) => error instanceof ChatApiError && error.status === 502 && error.code === 'HTTP_502',
    )
  } finally {
    globalThis.fetch = original
  }
})

test('describeError shows message, code and request id', () => {
  const error = new ChatApiError({ status: 500, code: 'INTERNAL_ERROR', message: '服务器内部错误', requestId: 'abc' })
  assert.equal(describeError(error), '服务器内部错误 [INTERNAL_ERROR]（请求标识 abc）')
  assert.equal(describeError(new Error('boom')), 'boom')
})

/** Serve one fixed JSON envelope for every request, as the API does. */
async function withEnvelope<T>(envelope: unknown, run: () => Promise<T>): Promise<T> {
  const original = globalThis.fetch
  globalThis.fetch = (async () =>
    new Response(JSON.stringify(envelope), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })) as typeof fetch
  try {
    return await run()
  } finally {
    globalThis.fetch = original
  }
}

test('the session list is `data.sessions`, not `data` itself', async () => {
  const row = { session_id: 's1', title: '你好', status: 'idle', updated_at: null, error: null }
  const rows = await withEnvelope({ code: 'OK', message: 'success', data: { sessions: [row] }, request_id: 'r1' }, () =>
    listSessions(),
  )
  assert.deepEqual(rows, [row])
})

test('a session list without the `sessions` array is an error, never a crash later', async () => {
  await withEnvelope({ code: 'OK', message: 'success', data: { sessions: 'oops' }, request_id: 'r2' }, async () => {
    await assert.rejects(listSessions(), (error: unknown) => {
      assert.ok(error instanceof ChatApiError)
      assert.equal(error.code, 'INVALID_RESPONSE')
      return true
    })
  })
})

test('trace reads the session-scoped run endpoint', async () => {
  const trace = {
    session_id: 's1',
    run_id: 'r1',
    request_id: 'req-1',
    runtime_run_id: 'runtime-1',
    status: 'succeeded',
    error: null,
    timestamps: { created_at: null, submitted_at: null, started_at: null, ended_at: null },
    context: {
      adapter: 'mock',
      environment: 'local',
      model: null,
      permission_mode: 'default',
      workspace_ref: 'chat/s1',
      cli_env_key: null,
      cli_session_id: null,
    },
    usage: null,
    events: [],
  }
  assert.deepEqual(
    await withEnvelope({ code: 'OK', message: 'success', data: trace, request_id: 'r5' }, () =>
      fetchTrace('s1', 'r1'),
    ),
    trace,
  )
})

test('history and stop read the documented `data` fields', async () => {
  const history = { session_id: 's1', status: 'running', error: null, messages: [] }
  assert.deepEqual(
    await withEnvelope({ code: 'OK', message: 'success', data: history, request_id: 'r3' }, () => fetchMessages('s1')),
    history,
  )
  const stop = { session_id: 's1', run_id: null, accepted: false, status: 'idle' }
  assert.deepEqual(
    await withEnvelope({ code: 'OK', message: 'success', data: stop, request_id: 'r4' }, () => requestStop('s1')),
    stop,
  )
})

test('session lifecycle actions use the documented methods and payloads', async () => {
  const session = {
    session_id: 's1',
    title: '新标题',
    status: 'idle',
    updated_at: null,
    archived_at: null,
    error: null,
  }
  const calls: Array<{ url: string; method: string; body: string | null }> = []
  const original = globalThis.fetch
  globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : String(input)
    calls.push({
      url,
      method: init?.method ?? 'GET',
      body: typeof init?.body === 'string' ? init.body : null,
    })
    const data = url.includes('/sessions?') ? { sessions: [session] } : session
    return new Response(
      JSON.stringify({ code: 'OK', message: 'success', data, request_id: 'r6' }),
      { status: 200, headers: { 'content-type': 'application/json' } },
    )
  }) as typeof fetch
  try {
    assert.deepEqual(await listSessions(true), [session])
    assert.deepEqual(await renameSession('s1', '新标题'), session)
    assert.deepEqual(await archiveSession('s1', true), session)
    assert.deepEqual(await deleteSession('s1'), session)
    assert.deepEqual(calls, [
      { url: '/api/v1/chat/sessions?include_archived=true', method: 'GET', body: null },
      { url: '/api/v1/chat/sessions/s1', method: 'PATCH', body: '{"title":"新标题"}' },
      { url: '/api/v1/chat/sessions/s1/archive', method: 'POST', body: '{"archived":true}' },
      { url: '/api/v1/chat/sessions/s1', method: 'DELETE', body: null },
    ])
  } finally {
    globalThis.fetch = original
  }
})
