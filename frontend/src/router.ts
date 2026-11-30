import { useEffect, useState } from 'react'

export type RouteName = 'login' | 'register' | 'profile' | 'app'
export type Route = { name: RouteName }

function normalizeBase(value: string | undefined): string {
  if (!value || value === '/') return ''
  const withLeadingSlash = value.startsWith('/') ? value : `/${value}`
  return withLeadingSlash.replace(/\/+$/, '')
}

/** Vite always ends BASE_URL with a slash; normalize it for path comparisons. */
export const BASE_PATH = normalizeBase(import.meta.env?.BASE_URL)

function stripBase(pathname: string, base: string): string {
  const clean = pathname.split(/[?#]/, 1)[0] || '/'
  if (!base) return clean
  if (clean === base) return '/'
  if (clean.startsWith(`${base}/`)) return clean.slice(base.length) || '/'
  return clean
}

/** Map a pathname to the only three routes the app has. */
export function parsePath(pathname: string, base: string = BASE_PATH): Route {
  const path = stripBase(pathname, normalizeBase(base)).replace(/\/+$/, '') || '/'
  if (path === '/login') return { name: 'login' }
  if (path === '/register') return { name: 'register' }
  if (path === '/settings/profile') return { name: 'profile' }
  return { name: 'app' }
}

/** Build an in-app href, preserving the configured Vite base path. */
export function buildHref(path: string, base: string = BASE_PATH): string {
  const normalized = path.startsWith('/') ? path : `/${path}`
  const prefix = normalizeBase(base)
  if (normalized === '/') return `${prefix}/`
  return `${prefix}${normalized}`
}

/**
 * Navigate without react-router. A popstate event is dispatched so useRoute()
 * subscribers see pushState/replaceState navigations too.
 */
export function navigate(to: string, options: { replace?: boolean } = {}): void {
  if (typeof window === 'undefined') return
  const href = buildHref(to)
  if (options.replace) window.history.replaceState(window.history.state, '', href)
  else window.history.pushState(window.history.state, '', href)
  window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }))
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() =>
    typeof window === 'undefined' ? { name: 'app' } : parsePath(window.location.pathname),
  )

  useEffect(() => {
    const onChange = () => setRoute(parsePath(window.location.pathname))
    window.addEventListener('popstate', onChange)
    return () => window.removeEventListener('popstate', onChange)
  }, [])

  return route
}
