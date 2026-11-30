/**
 * Run with: npm test   (Node's built-in runner; TypeScript is stripped natively.)
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { buildHref, parsePath } from '../src/router.ts'

test('parsePath recognizes the auth routes and treats all other paths as app', () => {
  assert.deepEqual(parsePath('/login'), { name: 'login' })
  assert.deepEqual(parsePath('/register'), { name: 'register' })
  assert.deepEqual(parsePath('/settings/profile'), { name: 'profile' })
  assert.deepEqual(parsePath('/'), { name: 'app' })
  assert.deepEqual(parsePath('/tasks'), { name: 'app' })
  assert.deepEqual(parsePath('/settings/profile/security'), { name: 'app' })
})

test('parsePath handles trailing slashes and a configured base path', () => {
  assert.deepEqual(parsePath('/login/'), { name: 'login' })
  assert.deepEqual(parsePath('/sa/login', '/sa/'), { name: 'login' })
  assert.deepEqual(parsePath('/sa/settings/profile', '/sa/'), { name: 'profile' })
  assert.deepEqual(parsePath('/sa/tasks/abc', '/sa/'), { name: 'app' })
})

test('buildHref keeps in-app hrefs consistent', () => {
  assert.equal(buildHref('/'), '/')
  assert.equal(buildHref('/login'), '/login')
  assert.equal(buildHref('register'), '/register')
  assert.equal(buildHref('/settings/profile'), '/settings/profile')
})

test('buildHref preserves the configured base path', () => {
  assert.equal(buildHref('/', '/sa/'), '/sa/')
  assert.equal(buildHref('/login', '/sa/'), '/sa/login')
  assert.equal(buildHref('/settings/profile', '/sa'), '/sa/settings/profile')
})
