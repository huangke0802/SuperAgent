import { useState, type FormEvent } from 'react'
import {
  changePassword,
  describeError,
  isPasswordChangeRequired,
  type AuthIdentity,
} from '../api/auth.ts'
import { navigate } from '../router.ts'

type PersonalSettingsViewProps = {
  identity: AuthIdentity
  onPasswordChanged?: (identity: AuthIdentity) => void
}

export function PersonalSettingsView({ identity, onPasswordChanged }: PersonalSettingsViewProps) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const avatarLetter = identity.username.trim().charAt(0).toUpperCase() || 'S'

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy) return
    if (newPassword !== confirmPassword) {
      setError('两次输入的新密码不一致')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const updated = await changePassword({
        current_password: currentPassword,
        new_password: newPassword,
        confirm_password: confirmPassword,
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      onPasswordChanged?.(updated)
    } catch (cause) {
      if (isPasswordChangeRequired(cause)) {
        navigate('/settings/profile', { replace: true })
        return
      }
      setError(describeError(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-page">
      <main className="auth-card cv-card auth-settings">
        <div className="auth-settings__avatar-row">
          <div className="auth-avatar" aria-label="用户头像">
            {avatarLetter}
          </div>
          <div className="auth-settings__avatar-info">
            <p className="auth-settings__identity">{identity.username}</p>
            <p className="auth-settings__org">{identity.organization_slug}</p>
          </div>
          <button
            className="cv-button cv-button--ghost cv-button--sm"
            type="button"
            disabled
            title="暂未开放"
          >
            上传图片
          </button>
        </div>

        <h1 className="auth-title">个人设置</h1>
        <p className="auth-warning">
          这是别人为你设置的初始密码，请先改成你自己的密码再继续。
        </p>

        <form className="auth-form" onSubmit={submit}>
          <label className="cv-field auth-field">
            <span className="cv-field__label">当前密码</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="password"
                value={currentPassword}
                onChange={(event) => setCurrentPassword(event.target.value)}
                placeholder="请输入当前密码"
                autoComplete="current-password"
                required
              />
            </span>
          </label>
          <label className="cv-field auth-field">
            <span className="cv-field__label">新密码</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="password"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
                placeholder="至少 8 位"
                autoComplete="new-password"
                minLength={8}
                required
              />
            </span>
          </label>
          <label className="cv-field auth-field">
            <span className="cv-field__label">确认新密码</span>
            <span className="cv-field__control">
              <input
                className="cv-input"
                type="password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                placeholder="请再次输入新密码"
                autoComplete="new-password"
                minLength={8}
                required
              />
            </span>
          </label>
          {error && (
            <p className="auth-error" role="alert">
              {error}
            </p>
          )}
          <div className="auth-settings__actions">
            <button className="cv-button cv-button--primary auth-submit" type="submit" disabled={busy}>
              {busy ? '修改中…' : '修改密码'}
            </button>
          </div>
        </form>
        <p className="auth-footer">SuperAgent · 自托管 AI 工作平台</p>
      </main>
    </div>
  )
}
