/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ChatApiError,
  changePassword,
  fetchMe,
  isPasswordChangeRequired,
  isUnauthorizedError,
  login,
  logout,
  registerOrganization,
} from '../src/api/auth.ts'

type Reply = { status?: number; data?: unknown; code?: string; message?: string }

type Call = { url: string; init?: RequestInit }

function mockFetch(reply: Reply) {
  const calls: Call[] = []
  const original = globalThis.fetch
  globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init })
    return new Response(
      JSON.stringify({
        code: reply.code ?? 'OK',
        message: reply.message ?? '',
        data: reply.data ?? {},
        request_id: 'req-auth',
      }),
      {
        status: reply.status ?? 200,
        headers: { 'Content-Type': 'application/json' },
      },
    )
  }
  return {
    calls,
    restore: () => {
      globalThis.fetch = original
    },
  }
}

function assertCommonHeaders(init: RequestInit | undefined) {
  const headers = new Headers(init?.headers)
  assert.equal(init?.credentials, 'include')
  assert.equal(headers.get('X-Requested-With'), 'SuperAgent')
  assert.equal(headers.get('Accept'), 'application/json')
  assert.equal(headers.get('Content-Type'), 'application/json')
}

test('registerOrganization posts the documented body to /register', async () => {
  const data = {
    organization_id: 'org-1',
    organization_slug: 'okg',
    organization_name: '欧科集团',
    username: 'okg',
    temporary_password: 'temp-pass',
  }
  const api = mockFetch({ status: 201, data })
  try {
    assert.deepEqual(
      await registerOrganization({ organization_name: '欧科集团', organization_slug: 'okg' }),
      data,
    )
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/auth/register')
    assert.equal(call?.init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(call?.init?.body)), {
      organization_name: '欧科集团',
      organization_slug: 'okg',
    })
    assertCommonHeaders(call?.init)
  } finally {
    api.restore()
  }
})

test('login posts credentials and returns the identity', async () => {
  const data = {
    user_id: 'u-1',
    username: 'okg',
    organization_id: 'org-1',
    organization_slug: 'okg',
    organization_name: '欧科集团',
    is_admin: true,
    identity_id: 'id-1',
    must_change_password: false,
  }
  const api = mockFetch({ data })
  try {
    assert.deepEqual(
      await login({ organization_slug: 'okg', username: 'okg', password: 'secret' }),
      data,
    )
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/auth/login')
    assert.equal(call?.init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(call?.init?.body)), {
      organization_slug: 'okg',
      username: 'okg',
      password: 'secret',
    })
    assertCommonHeaders(call?.init)
  } finally {
    api.restore()
  }
})

test('fetchMe reads /me without a body', async () => {
  const data = {
    user_id: 'u-1',
    username: 'okg',
    organization_id: 'org-1',
    organization_slug: 'okg',
    organization_name: '欧科集团',
    is_admin: true,
    identity_id: 'id-1',
    must_change_password: true,
  }
  const api = mockFetch({ data })
  try {
    assert.deepEqual(await fetchMe(), data)
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/auth/me')
    assert.equal(call?.init?.method, 'GET')
    assert.equal(call?.init?.body, undefined)
    assertCommonHeaders(call?.init)
  } finally {
    api.restore()
  }
})

test('logout posts an empty object to /logout', async () => {
  const api = mockFetch({ data: {} })
  try {
    assert.deepEqual(await logout(), {})
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/auth/logout')
    assert.equal(call?.init?.method, 'POST')
    assert.equal(call?.init?.body, '{}')
    assertCommonHeaders(call?.init)
  } finally {
    api.restore()
  }
})

test('changePassword posts the documented fields', async () => {
  const data = {
    user_id: 'u-1',
    username: 'okg',
    organization_id: 'org-1',
    organization_slug: 'okg',
    organization_name: '欧科集团',
    is_admin: true,
    identity_id: 'id-1',
    must_change_password: false,
  }
  const api = mockFetch({ data })
  try {
    assert.deepEqual(
      await changePassword({
        current_password: 'temporary',
        new_password: 'new-secret',
        confirm_password: 'new-secret',
      }),
      data,
    )
    const call = api.calls[0]
    assert.equal(call?.url, '/api/v1/auth/change-password')
    assert.equal(call?.init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(call?.init?.body)), {
      current_password: 'temporary',
      new_password: 'new-secret',
      confirm_password: 'new-secret',
    })
    assertCommonHeaders(call?.init)
  } finally {
    api.restore()
  }
})

test('a 401 becomes ChatApiError and is recognized by the helper', async () => {
  const api = mockFetch({
    status: 401,
    code: 'UNAUTHORIZED',
    message: '请先登录',
    data: {},
  })
  try {
    await assert.rejects(fetchMe(), (error: unknown) => {
      assert.ok(error instanceof ChatApiError)
      assert.equal(error.status, 401)
      assert.equal(error.code, 'UNAUTHORIZED')
      assert.equal(isUnauthorizedError(error), true)
      return true
    })
  } finally {
    api.restore()
  }
})

test('the 403 password-change code is recognized', () => {
  const error = new ChatApiError({
    status: 403,
    code: 'PASSWORD_CHANGE_REQUIRED',
    message: '请先修改初始密码',
    requestId: null,
  })
  assert.equal(isPasswordChangeRequired(error), true)
  assert.equal(isUnauthorizedError(error), false)
})
