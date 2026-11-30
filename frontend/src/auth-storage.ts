export const LAST_ORG_KEY = 'superagent.last_org'
export const LOGIN_PREFILL_ORG_KEY = 'superagent.login_org'
export const LOGIN_PREFILL_USERNAME_KEY = 'superagent.login_username'

function read(store: Storage | null, key: string): string {
  if (!store) return ''
  try {
    return store.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function write(store: Storage | null, key: string, value: string): void {
  if (!store) return
  try {
    if (value) store.setItem(key, value)
    else store.removeItem(key)
  } catch {
    // Storage can be unavailable in private browsing; login still works.
  }
}

function localStore(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage
  } catch {
    return null
  }
}

function sessionStore(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage
  } catch {
    return null
  }
}

export function readLastOrganization(): string {
  return read(localStore(), LAST_ORG_KEY)
}

export function rememberOrganization(organizationSlug: string): void {
  write(localStore(), LAST_ORG_KEY, organizationSlug.trim())
}

export type LoginPrefill = { organizationSlug: string; username: string }

export function readLoginPrefill(): LoginPrefill {
  const store = sessionStore()
  return {
    organizationSlug: read(store, LOGIN_PREFILL_ORG_KEY),
    username: read(store, LOGIN_PREFILL_USERNAME_KEY),
  }
}

export function saveLoginPrefill(organizationSlug: string, username: string): void {
  const store = sessionStore()
  write(store, LOGIN_PREFILL_ORG_KEY, organizationSlug.trim())
  write(store, LOGIN_PREFILL_USERNAME_KEY, username.trim())
}

export function clearLoginPrefill(): void {
  const store = sessionStore()
  write(store, LOGIN_PREFILL_ORG_KEY, '')
  write(store, LOGIN_PREFILL_USERNAME_KEY, '')
}
