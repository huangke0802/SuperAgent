/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  checkCliEngine,
  createBinding,
  createProvider,
  deleteBinding,
  deleteProvider,
  listBindings,
  listCliEngines,
  listProviderModels,
  listProviders,
  listSelections,
  refreshProvider,
  setSelection,
  updateBinding,
  updateProvider,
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

function callsOf(api: { calls: Call[] }): string[] {
  return api.calls.map((call) => `${call.init?.method ?? 'GET'} ${call.url}`)
}

const CLI_KEYS = ['local', 'claude', 'kimi', 'zcode', 'qwen', 'qoder']

test('CLI engines are read from /cli-engines and tianyi is never a CLI request', async () => {
  const engines = CLI_KEYS.map((key) => ({
    key,
    label: key.toUpperCase(),
    program: key,
    install_command: `npm install -g ${key}`,
    version_command: `${key} --version`,
    installed: key === 'local',
    version: key === 'local' ? '1.0.0' : null,
    status: key === 'local' ? 'installed' : 'missing',
    config_dir: null,
    config_home_env: null,
    supports_resume: key === 'claude',
  }))
  const api = mockFetch([
    { data: { engines } },
    ...CLI_KEYS.map((key) => ({ data: { engine: { ...engines[CLI_KEYS.indexOf(key)]!, status: 'checked' } } })),
  ])
  try {
    const loaded = await listCliEngines()
    assert.deepEqual(
      loaded.map((engine) => engine.key),
      CLI_KEYS,
    )
    assert.ok(!loaded.some((engine) => engine.key === 'tianyi'))
    for (const key of CLI_KEYS) {
      const checked = await checkCliEngine(key)
      assert.equal(checked.status, 'checked')
    }
    assert.deepEqual(callsOf(api), [
      'GET /api/v1/models/cli-engines',
      ...CLI_KEYS.map((key) => `POST /api/v1/models/cli-engines/${key}/check`),
    ])
    assert.ok(!api.calls.some((call) => call.url.includes('tianyi')))
    api.calls.forEach((call) => {
      assertCommonHeaders(call)
      assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('provider list, create, refresh, models and delete use the documented contract', async () => {
  const api = mockFetch([
    { data: { providers: [{ id: 'p1', name: 'OpenAI' }] } },
    { status: 201, data: { provider: { id: 'p/2' }, models: [{ call_name: 'glm-5' }] } },
    { data: { provider: { id: 'p/2', status: 'ok' }, models: [] } },
    { data: { provider: { id: 'p/2' }, models: [{ call_id: 'm1' }] } },
    { data: { models: [{ call_name: 'glm-5', available: true }] } },
    { data: {} },
  ])
  try {
    const providers = await listProviders()
    assert.equal(providers[0]?.id, 'p1')
    const created = await createProvider({
      name: '天翼 Token Plan',
      kind: 'relay',
      vendor: 'tianyi',
      protocol: 'anthropic',
      base_url: 'https://ai.ctaigw.cn/coding',
      api_key: 'plaintext-key',
      model_source: 'static',
    })
    assert.equal(created.provider.id, 'p/2')
    assert.equal(created.models[0]?.call_name, 'glm-5')
    const refreshed = await refreshProvider('p/2')
    assert.equal(refreshed.provider.status, 'ok')
    await updateProvider('p/2', { protocol: 'openai' })
    const models = await listProviderModels('p/2')
    assert.equal(models[0]?.call_name, 'glm-5')
    await deleteProvider('p/2')
    assert.deepEqual(callsOf(api), [
      'GET /api/v1/models/providers',
      'POST /api/v1/models/providers',
      'POST /api/v1/models/providers/p%2F2/refresh',
      'PATCH /api/v1/models/providers/p%2F2',
      'GET /api/v1/models/providers/p%2F2/models',
      'DELETE /api/v1/models/providers/p%2F2',
    ])
    assert.deepEqual(bodyOf(api.calls[1]), {
      name: '天翼 Token Plan',
      kind: 'relay',
      vendor: 'tianyi',
      protocol: 'anthropic',
      base_url: 'https://ai.ctaigw.cn/coding',
      models_url: null,
      api_key: 'plaintext-key',
      model_source: 'static',
    })
    assert.deepEqual(bodyOf(api.calls[3]), { protocol: 'openai' })
    api.calls.forEach((call) => {
      assertCommonHeaders(call)
      if (!['POST', 'PATCH'].includes(call.init?.method ?? 'GET')) assert.equal(bodyOf(call), undefined)
    })
  } finally {
    api.restore()
  }
})

test('updateProvider omits an empty api key and sends only supplied fields', async () => {
  const api = mockFetch([
    { data: { provider: { id: 'p1' }, models: [] } },
    { data: { provider: { id: 'p1' }, models: [] } },
  ])
  try {
    await updateProvider('p1', {
      name: '新名称',
      models_url: 'https://example.test/models',
      api_key: '',
      model_source: 'auto',
    })
    await updateProvider('p1', { api_key: 'rotated-key', base_url: 'https://example.test/v2' })
    assert.deepEqual(bodyOf(api.calls[0]), {
      name: '新名称',
      models_url: 'https://example.test/models',
      model_source: 'auto',
    })
    assert.equal(bodyOf(api.calls[0])?.api_key, undefined)
    assert.deepEqual(bodyOf(api.calls[1]), {
      api_key: 'rotated-key',
      base_url: 'https://example.test/v2',
    })
    api.calls.forEach((call) => assertCommonHeaders(call))
  } finally {
    api.restore()
  }
})

test('bindings are created, updated and deleted with encoded ids', async () => {
  const api = mockFetch([
    { data: { bindings: [{ id: 'b1', cli_key: 'claude' }] } },
    { status: 201, data: { binding: { id: 'b/2', cli_key: 'local' } } },
    { data: { binding: { id: 'b/2', enabled: false, default_model_id: 'glm-5' } } },
    { data: {} },
  ])
  try {
    const bindings = await listBindings()
    assert.equal(bindings[0]?.id, 'b1')
    const created = await createBinding({ cli_key: 'local', provider_id: 'p/1', priority: 2, enabled: true })
    assert.equal(created.id, 'b/2')
    const updated = await updateBinding('b/2', { enabled: false, default_model_id: 'glm-5' })
    assert.equal(updated.default_model_id, 'glm-5')
    await deleteBinding('b/2')
    assert.deepEqual(callsOf(api), [
      'GET /api/v1/models/bindings',
      'POST /api/v1/models/bindings',
      'PATCH /api/v1/models/bindings/b%2F2',
      'DELETE /api/v1/models/bindings/b%2F2',
    ])
    assert.deepEqual(bodyOf(api.calls[1]), {
      cli_key: 'local',
      provider_id: 'p/1',
      priority: 2,
      enabled: true,
    })
    assert.deepEqual(bodyOf(api.calls[2]), { enabled: false, default_model_id: 'glm-5' })
    assert.equal(bodyOf(api.calls[3]), undefined)
    api.calls.forEach((call) => assertCommonHeaders(call))
  } finally {
    api.restore()
  }
})

test('selections are read from /selections and setSelection posts the exact model reference', async () => {
  const api = mockFetch([
    {
      data: {
        selections: [
          {
            cli_key: 'claude',
            cli_label: 'Claude Code',
            provider_id: 'p1',
            provider_name: '天翼 Token Plan',
            binding_id: 'b1',
            default_model_id: 'glm-5',
            models: [{ call_name: 'glm-5', call_id: 'glm-5', display_name: 'GLM-5' }],
          },
        ],
      },
    },
    { data: { cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5' } },
  ])
  try {
    const selections = await listSelections()
    assert.equal(selections[0]?.cli_label, 'Claude Code')
    assert.equal(selections[0]?.models[0]?.display_name, 'GLM-5')
    const result = await setSelection({ cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5' })
    assert.deepEqual(result, { cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5' })
    assert.deepEqual(callsOf(api), [
      'GET /api/v1/models/selections',
      'POST /api/v1/models/selections',
    ])
    assert.deepEqual(bodyOf(api.calls[1]), {
      cli_key: 'claude',
      binding_id: 'b1',
      model_ref: 'glm-5',
    })
    api.calls.forEach((call) => {
      assertCommonHeaders(call)
      assert.equal(call.init?.credentials, 'include')
    })
    assert.ok(!api.calls.some((call) => call.url.includes('tianyi')))
  } finally {
    api.restore()
  }
})

test('setSelection forwards session_id only when supplied', async () => {
  const api = mockFetch([
    { data: { cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5' } },
    { data: { cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5' } },
  ])
  try {
    await setSelection({ cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5', session_id: 's/1' })
    await setSelection({ cli_key: 'claude', binding_id: 'b1', model_ref: 'glm-5', session_id: null })
    assert.deepEqual(bodyOf(api.calls[0]), {
      cli_key: 'claude',
      binding_id: 'b1',
      model_ref: 'glm-5',
      session_id: 's/1',
    })
    assert.deepEqual(bodyOf(api.calls[1]), {
      cli_key: 'claude',
      binding_id: 'b1',
      model_ref: 'glm-5',
      session_id: null,
    })
    api.calls.forEach((call) => assertCommonHeaders(call))
  } finally {
    api.restore()
  }
})

test('a 401 response becomes a ChatApiError with the backend message', async () => {
  const api = mockFetch([{ status: 401, code: 'UNAUTHORIZED', message: '登录已失效' }])
  try {
    await assert.rejects(
      () => listProviders(),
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

test('malformed list responses and network failures are reported as ChatApiError', async () => {
  const api = mockFetch([{ data: {} }, { fail: new Error('offline') }])
  try {
    await assert.rejects(
      () => listCliEngines(),
      (error: unknown) => error instanceof ChatApiError && error.code === 'INVALID_RESPONSE',
    )
    await assert.rejects(
      () => listSelections(),
      (error: unknown) => error instanceof ChatApiError && error.code === 'NETWORK_ERROR',
    )
  } finally {
    api.restore()
  }
})
