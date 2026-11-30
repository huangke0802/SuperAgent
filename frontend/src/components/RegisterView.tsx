import { useState, type FormEvent, type MouseEvent } from 'react'
import {
  describeError,
  registerOrganization,
  type RegisterOrganizationResult,
} from '../api/auth.ts'
import { saveLoginPrefill } from '../auth-storage.ts'
import { buildHref, navigate } from '../router.ts'

export function RegisterView() {
  const [organizationName, setOrganizationName] = useState('')
  const [organizationSlug, setOrganizationSlug] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState<RegisterOrganizationResult | null>(null)
  const [copyStatus, setCopyStatus] = useState('')

  const copyAll = async () => {
    if (!created) return
    const text = [
      `组织：${created.organization_slug}`,
      `用户名：${created.username}`,
      `密码：${created.temporary_password}`,
    ].join('\n')
    try {
      await navigator.clipboard.writeText(text)
      setCopyStatus('已复制，请妥善保存')
    } catch {
      setCopyStatus('复制失败，请手动复制上方信息')
    }
  }

  const followLoginLink = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    navigate('/login')
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const result = await registerOrganization({
        organization_name: organizationName.trim(),
        organization_slug: organizationSlug.trim(),
      })
      saveLoginPrefill(result.organization_slug, result.username)
      setCreated(result)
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

        <h1 className="auth-title">注册组织</h1>
        <p className="auth-description">
          注册后你会得到这个组织的管理员账号。每个组织的数据、模型和 Key 都是独立的。
        </p>

        {created ? (
          <div className="auth-result" role="status">
            <p className="auth-result__title">组织已创建</p>
            <p className="auth-result__warning">
              请现在保存：密码只显示这一次。首次登录时需要改成你自己的密码再继续。
            </p>
            <dl className="auth-result__list">
              <div className="auth-result__row">
                <dt>组织</dt>
                <dd className="auth-result__value cv-mono">{created.organization_slug}</dd>
              </div>
              <div className="auth-result__row">
                <dt>用户名</dt>
                <dd className="auth-result__value cv-mono">{created.username}</dd>
              </div>
              <div className="auth-result__row">
                <dt>密码</dt>
                <dd className="auth-result__value cv-mono">{created.temporary_password}</dd>
              </div>
            </dl>
            {copyStatus && <p className="auth-result__copy-status">{copyStatus}</p>}
            <div className="auth-result__actions">
              <button className="cv-button cv-button--secondary" type="button" onClick={copyAll}>
                全部复制
              </button>
              <button
                className="cv-button cv-button--primary auth-submit"
                type="button"
                onClick={() => navigate('/login', { replace: true })}
              >
                去登录
              </button>
            </div>
          </div>
        ) : (
          <form className="auth-form" onSubmit={submit}>
            <label className="cv-field auth-field">
              <span className="cv-field__label">组织名称</span>
              <span className="cv-field__control">
                <input
                  className="cv-input"
                  type="text"
                  value={organizationName}
                  onChange={(event) => setOrganizationName(event.target.value)}
                  placeholder="例如：欧科集团"
                  required
                />
              </span>
            </label>
            <label className="cv-field auth-field">
              <span className="cv-field__label">英文名</span>
              <span className="cv-field__control">
                <input
                  className="cv-input"
                  type="text"
                  value={organizationSlug}
                  onChange={(event) => setOrganizationSlug(event.target.value)}
                  placeholder="例如 okg"
                  pattern="[a-z0-9-]{3,32}"
                  required
                />
              </span>
              <span className="auth-help">小写字母、数字和连字符，3 到 32 位。登录时要填写它，它也是管理员的用户名。</span>
            </label>
            {error && (
              <p className="auth-error" role="alert">
                {error}
              </p>
            )}
            <button className="cv-button cv-button--primary auth-submit" type="submit" disabled={busy}>
              {busy ? '注册中…' : '注册'}
            </button>
          </form>
        )}

        <p className="auth-links">
          <a href={buildHref('/login')} onClick={followLoginLink}>
            返回登录
          </a>
        </p>
        <p className="auth-footer">SuperAgent · 自托管 AI 工作平台</p>
      </main>
    </div>
  )
}
