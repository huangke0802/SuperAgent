/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  createSource,
  deleteSource,
  listModels,
  listPresets,
  listSources,
  refreshSource,
  updateSource,
} from '../src/api/models.ts'

type Reply = {
  status?: number
  data?: unknown
  code?: string | null
  message?: string
  requestId?: string | null
  headers?: Record<string, string>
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

function assertCommonHeaders(call: Call | undefined): void {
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

test('presets and sources are read with GET and no request body', async () => {
  const api = mockFetch([
    {
      data: {
        presets: [
          {
            key: 'glm',
            label: 'GLM',
            cli_program: 'glm',
            models_url: 'https://example.test/models',
            base_url: 'https://example.test',
            env_template: 'GLM_API_KEY',
            supports_runtime: true,
          },
        ],
      },
    },
    { data: { sources: [{ id: 's1', name: 'GLM' }] } },
  ])
  try {
    const presets = await listPresets()
    const sources = await listSources()
    assert.equal(presets[0]?.key, 'glm')
    assert.equal(sources[0]?.id, 's1')
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      ['GET /api/v1/models/presets', 'GET /api/v1/models/sources'],
    )
    api.calls.forEach((call) => {
      assertCommonHeaders(call)
      assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('createSource posts the documented fields including the plaintext key', async () => {
  const api = mockFetch([{ status: 201, data: { source: { id: 's2' }, models: [{ id: 'm1' }] } }])
  try {
    const result = await createSource({
      preset: 'glm',
      name: 'GLM 配置',
      base_url: 'https://example.test',
      models_url: 'https://example.test/models',
      api_key: 'plaintext-key',
      enabled: true,
    })
    assert.equal(result.source.id, 's2')
    assert.equal(result.models[0]?.id, 'm1')
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/models/sources')
    assert.equal(call?.init?.method, 'POST')
    assertCommonHeaders(call)
    assert.deepEqual(bodyOf(call), {
      preset: 'glm',
      name: 'GLM 配置',
      base_url: 'https://example.test',
      models_url: 'https://example.test/models',
      api_key: 'plaintext-key',
      enabled: true,
    })
  } finally {
    api.restore()
  }
})

test('updateSource encodes ids and omits empty api keys', async () => {
  const api = mockFetch([
    { data: { source: { id: 's/1' }, models: [] } },
    { data: { source: { id: 's/1' }, models: [] } },
  ])
  try {
    await updateSource('s/1', {
      name: '新名称',
      models_url: 'https://example.test/new-models',
      api_key: '',
      selected_model_id: 'm/2',
    })
    await updateSource('s/1', {
      base_url: 'https://example.test/v2',
      api_key: 'rotated-key',
      enabled: false,
    })
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      ['PATCH /api/v1/models/sources/s%2F1', 'PATCH /api/v1/models/sources/s%2F1'],
    )
    const first = bodyOf(api.calls[0])
    assert.deepEqual(first, {
      name: '新名称',
      models_url: 'https://example.test/new-models',
      selected_model_id: 'm/2',
    })
    assert.equal(first?.api_key, undefined)
    assert.deepEqual(bodyOf(api.calls[1]), {
      base_url: 'https://example.test/v2',
      api_key: 'rotated-key',
      enabled: false,
    })
    api.calls.forEach((call) => assertCommonHeaders(call))
  } finally {
    api.restore()
  }
})

test('refresh, delete and model listing use their documented paths and methods', async () => {
  const api = mockFetch([
    { data: { source: { id: 's1' }, models: [{ id: 'm1' }] } },
    { data: {} },
    { data: { models: [{ id: 'm2', available: true }] } },
  ])
  try {
    const refreshed = await refreshSource('s1')
    await deleteSource('s1')
    const models = await listModels('s1')
    assert.equal(refreshed.models[0]?.id, 'm1')
    assert.equal(models[0]?.id, 'm2')
    assert.deepEqual(
      api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`),
      [
        'POST /api/v1/models/sources/s1/refresh',
        'DELETE /api/v1/models/sources/s1',
        'GET /api/v1/models/sources/s1/models',
      ],
    )
    api.calls.forEach((call) => {
      assertCommonHeaders(call)
      assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('a 401 response becomes a ChatApiError with the backend message', async () => {
  const api = mockFetch([{ status: 401, code: 'UNAUTHORIZED', message: '登录已失效' }])
  try {
    await assert.rejects(
      () => listSources(),
      (error: unknown) =>
        error instanceof ChatApiError &&
        error.status === 401 &&
        error.code === 'UNAUTHORIZED' &&
        error.message === '登录已失效' &&
        error.requestId === 'req-test',
    )
  } finally {
    api.restore()
  }
})
