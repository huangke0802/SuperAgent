import { useEffect, useState, type FormEvent, type MouseEvent } from 'react'
import { describeError, login, type AuthIdentity } from '../api/auth.ts'
import {
  clearLoginPrefill,
  readLastOrganization,
  readLoginPrefill,
  rememberOrganization,
} from '../auth-storage.ts'
import { buildHref, navigate } from '../router.ts'

const LOGIN_METHODS = [
  { label: '用户名密码', enabled: true },
  { label: '手机验证码', enabled: false },
  { label: 'SSO', enabled: false },
  { label: '微信', enabled: false },
] as const

type LoginViewProps = {
  onAuthenticated?: (identity: AuthIdentity) => void
}

export function LoginView({ onAuthenticated }: LoginViewProps) {
  const [prefill] = useState(readLoginPrefill)
  const [organizationSlug, setOrganizationSlug] = useState(
    () => prefill.organizationSlug || readLastOrganization(),
  )
  const [username, setUsername] = useState(() => prefill.username)
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (prefill.organizationSlug || prefill.username) clearLoginPrefill()
  }, [prefill])

  const followRegisterLink = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    navigate('/register')
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const identity = await login({
        organization_slug: organizationSlug.trim(),
        username: username.trim(),
        password,
      })
      rememberOrganization(identity.organization_slug || organizationSlug.trim())
      clearLoginPrefill()
      onAuthenticated?.(identity)
      navigate(identity.must_change_password ? '/settings/profile' : '/', { replace: true })
    } catch (cause) {
      setError(describeError(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-page">
      <main className="auth-card cv-card">
        <div className="auth-card__top">
          <img
            className="auth-logo"
            src={`${import.meta.env.BASE_URL}superagent-logo.png`}
            alt="SuperAgent"
          />
          <div className="auth-language cv-segmented" aria-label="语言展示">
            <span className="cv-segmented__item">EN</span>
            <span className="cv-segmented__item cv-segmented__item--active">中文</span>
          </div>
        </div>

        <h1 className="auth-title">登录 SuperAgent</h1>
        <div className="auth-tabs cv-segmented" role="tablist" aria-label="登录方式">
          {LOGIN_METHODS.map((method) => (
            <button
              className={`cv-segmented__item ${method.enabled ? 'cv-segmented__item--active' : ''}`}
              key={method.label}
              type="button"
              role="tab"
              aria-selected={method.enabled}
              disabled={!method.enabled}
              title={method.enabled ? undefined : '暂未开放'}
            >
              {method.label}
            </button>
          ))}
        </div>

        <form className="auth-form" onSubmit={submit}>
          <label className="cv-field auth-field">
            <span className="cv-field__label">组织</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="text"
                value={organizationSlug}
                onChange={(event) => setOrganizationSlug(event.target.value)}
                placeholder="组织英文名"
                autoComplete="organization"
                required
              />
            </span>
          </label>
          <label className="cv-field auth-field">
            <span className="cv-field__label">用户名</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="text"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                placeholder="管理员用户名"
                autoComplete="username"
                required
              />
            </span>
          </label>
          <label className="cv-field auth-field">
            <span className="cv-field__label">密码</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="请输入密码"
                autoComplete="current-password"
                required
              />
            </span>
          </label>
          {error && (
            <p className="auth-error" role="alert">
              {error}
            </p>
          )}
          <button className="cv-button cv-button--primary auth-submit" type="submit" disabled={busy}>
            {busy ? '登录中…' : '登录'}
          </button>
        </form>

        <p className="auth-links">
          第一次使用？{' '}
          <a href={buildHref('/register')} onClick={followRegisterLink}>
            注册一个组织
          </a>
        </p>
        <p className="auth-footer">SuperAgent · 自托管 AI 工作平台</p>
      </main>
    </div>
  )
}
