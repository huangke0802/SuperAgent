import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  createUser,
  describeError,
  listDirectoryUsers,
  listUsers,
  patchUser,
  type AdminUser,
  type DirectoryUser,
  type UserRole,
  type UserStatus,
} from '../api/auth.ts'

const EMPTY_CREATE = {
  username: '',
  display_name: '',
  company_role: 'member' as UserRole,
}

function roleOf(user: AdminUser): string {
  if (typeof user.company_role === 'string' && user.company_role) return user.company_role
  return user.is_admin ? 'admin' : 'member'
}

function statusOf(user: AdminUser): string {
  return typeof user.status === 'string' && user.status ? user.status : 'active'
}

function versionOf(user: AdminUser): number {
  // The server locks on the row `version`; `auth_version` changes only when a
  // role, status or password change ends the user's sessions.
  const value = user.version ?? user.expected_version ?? user.auth_version ?? 1
  return Number.isFinite(value) ? Number(value) : 1
}

function timeOf(value: string | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function statusTone(status: string): string {
  if (status === 'active') return 'cv-status--success'
  if (status === 'disabled') return 'cv-status--danger'
  return 'cv-status--warning'
}

export function UsersView() {
  const [users, setUsers] = useState<AdminUser[]>([])
  const [directory, setDirectory] = useState<DirectoryUser[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [createForm, setCreateForm] = useState(EMPTY_CREATE)
  const [saving, setSaving] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editForm, setEditForm] = useState({
    display_name: '',
    company_role: 'member' as UserRole,
    status: 'active' as UserStatus,
    expected_version: 1,
  })

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const [nextUsers, nextDirectory] = await Promise.all([
        listUsers(signal),
        listDirectoryUsers(signal),
      ])
      setUsers(nextUsers)
      setDirectory(nextDirectory)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setError(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const activeAdminCount = users.filter(
    (user) => roleOf(user) === 'admin' && statusOf(user) === 'active',
  ).length
  const editingUser = users.find((user) => user.user_id === editingId) ?? null
  const lastAdminWarning =
    editingUser !== null &&
    (editingUser.is_last_admin === true ||
      (activeAdminCount <= 1 &&
        roleOf(editingUser) === 'admin' &&
        statusOf(editingUser) === 'active')) &&
    (editForm.status !== 'active' || editForm.company_role !== 'admin')

  const openCreate = () => {
    setCreating(true)
    setEditingId(null)
    setCreateForm(EMPTY_CREATE)
    setNotice(null)
  }

  const openEdit = (user: AdminUser) => {
    setCreating(false)
    setEditingId(user.user_id)
    setEditForm({
      display_name: typeof user.display_name === 'string' ? user.display_name : '',
      company_role: roleOf(user) === 'admin' ? 'admin' : 'member',
      status: statusOf(user) === 'disabled' ? 'disabled' : 'active',
      expected_version: versionOf(user),
    })
    setNotice(null)
  }

  const submitCreate = async (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setNotice(null)
    try {
      const result = await createUser({
        username: createForm.username.trim(),
        display_name: createForm.display_name.trim(),
        company_role: createForm.company_role,
        status: 'active',
      })
      setNotice(
        result.temporary_password
          ? `已创建用户 ${result.user.username}；临时密码 ${result.temporary_password} 仅返回一次。`
          : `已创建用户 ${result.user.username}。`,
      )
      setCreating(false)
      setCreateForm(EMPTY_CREATE)
      await load()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const submitEdit = async (event: FormEvent) => {
    event.preventDefault()
    if (!editingUser) return
    setSaving(true)
    setNotice(null)
    try {
      await patchUser(editingUser.user_id, {
        display_name: editForm.display_name.trim(),
        company_role: editForm.company_role,
        status: editForm.status,
        expected_version: editForm.expected_version,
      })
      setNotice('用户配置已保存；版本冲突时请重新加载后再改。')
      setEditingId(null)
      await load()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="collab" aria-label="用户管理">
      <header className="collab__head">
        <div>
          <h1 className="collab__title">用户管理</h1>
          <p className="collab__sub">创建公司用户，调整角色与状态；每次修改都携带期望版本以避免覆盖并发更新。</p>
        </div>
        <div className="collab__actions">
          <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
            刷新
          </button>
          <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openCreate}>
            + 新建用户
          </button>
        </div>
      </header>

      {error && <div className="cv-alert cv-alert--danger" role="alert">{error}</div>}
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      {creating && (
        <form className="collab-form" onSubmit={(event) => void submitCreate(event)}>
          <h2 className="collab__section-title">新建用户</h2>
          <div className="collab__form-grid">
            <label className="cv-field">
              <span className="cv-field__label">用户名</span>
              <input
                className="cv-input"
                value={createForm.username}
                maxLength={64}
                onChange={(event) => setCreateForm({ ...createForm, username: event.target.value })}
                required
              />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">显示名</span>
              <input
                className="cv-input"
                value={createForm.display_name}
                maxLength={128}
                onChange={(event) => setCreateForm({ ...createForm, display_name: event.target.value })}
              />
            </label>
            <div className="cv-field">
              <span className="cv-field__label">公司角色</span>
              <div className="cv-segmented" role="group" aria-label="公司角色">
                {(['member', 'admin'] as const).map((role) => (
                  <button
                    key={role}
                    className={`cv-segmented__item ${createForm.company_role === role ? 'cv-segmented__item--active' : ''}`}
                    type="button"
                    aria-pressed={createForm.company_role === role}
                    onClick={() => setCreateForm({ ...createForm, company_role: role })}
                  >
                    {role === 'admin' ? '管理员' : '成员'}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <div className="collab__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={() => setCreating(false)}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
              {saving ? '创建中…' : '创建用户'}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <p className="collab__hint">正在加载用户…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
          <table className="cv-table collab__table">
            <thead>
              <tr>
                <th>用户</th>
                <th>角色 / 状态</th>
                <th>版本</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {users.map((user) => (
                <tr key={user.user_id}>
                  <td>
                    <div className="collab__primary">{user.display_name || user.username}</div>
                    <div className="collab__meta cv-mono">{user.user_id}</div>
                    {user.username !== (user.display_name || user.username) && (
                      <div className="collab__meta">@{user.username}</div>
                    )}
                  </td>
                  <td>
                    <div>{roleOf(user) === 'admin' ? '管理员' : '成员'}</div>
                    <span className={`cv-status ${statusTone(statusOf(user))}`}>
                      <span className="cv-status__dot" />
                      {statusOf(user) === 'active' ? '启用' : statusOf(user) === 'disabled' ? '已停用' : statusOf(user)}
                    </span>
                  </td>
                  <td className="cv-mono">{versionOf(user)}</td>
                  <td className="cv-mono">{timeOf(user.created_at)}</td>
                  <td>
                    <div className="cv-table__actions">
                      <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => openEdit(user)}>
                        编辑
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {users.length === 0 && <p className="collab__empty">还没有用户。可从通讯录核对后再创建。</p>}
        </div>
      )}

      {editingUser && (
        <form className="collab-form" onSubmit={(event) => void submitEdit(event)}>
          <h2 className="collab__section-title">编辑 {editingUser.display_name || editingUser.username}</h2>
          <div className="collab__form-grid">
            <label className="cv-field">
              <span className="cv-field__label">显示名</span>
              <input
                className="cv-input"
                value={editForm.display_name}
                maxLength={128}
                onChange={(event) => setEditForm({ ...editForm, display_name: event.target.value })}
              />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">期望版本（expected_version）</span>
              <input
                className="cv-input cv-mono"
                type="number"
                min={1}
                value={editForm.expected_version}
                onChange={(event) => setEditForm({ ...editForm, expected_version: Number(event.target.value) })}
                required
              />
            </label>
            <div className="cv-field">
              <span className="cv-field__label">公司角色</span>
              <div className="cv-segmented" role="group" aria-label="编辑公司角色">
                {(['member', 'admin'] as const).map((role) => (
                  <button
                    key={role}
                    className={`cv-segmented__item ${editForm.company_role === role ? 'cv-segmented__item--active' : ''}`}
                    type="button"
                    aria-pressed={editForm.company_role === role}
                    onClick={() => setEditForm({ ...editForm, company_role: role })}
                  >
                    {role === 'admin' ? '管理员' : '成员'}
                  </button>
                ))}
              </div>
            </div>
            <div className="cv-field">
              <span className="cv-field__label">状态</span>
              <div className="cv-segmented" role="group" aria-label="用户状态">
                {(['active', 'disabled'] as const).map((status) => (
                  <button
                    key={status}
                    className={`cv-segmented__item ${editForm.status === status ? 'cv-segmented__item--active' : ''}`}
                    type="button"
                    aria-pressed={editForm.status === status}
                    onClick={() => setEditForm({ ...editForm, status })}
                  >
                    {status === 'active' ? '启用' : '停用'}
                  </button>
                ))}
              </div>
            </div>
          </div>
          {lastAdminWarning && (
            <div className="cv-alert cv-alert--danger" role="status">
              这是最后一名启用的管理员；停用或降级后可能无法再管理用户。后端仍会做最终校验。
            </div>
          )}
          <div className="collab__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={() => setEditingId(null)}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
              {saving ? '保存中…' : '保存修改'}
            </button>
          </div>
        </form>
      )}

      {directory.length > 0 && (
        <section className="collab__directory">
          <h2 className="collab__section-title">通讯录中的用户</h2>
          <p className="collab__hint">仅展示后端返回的可选用户；创建与授权仍由接口决定。</p>
          <div className="collab__chips">
            {directory.map((user) => (
              <span className="cv-tag cv-tag--neutral" key={user.user_id}>
                {user.display_name || user.username}
                <span className="cv-mono"> {user.user_id}</span>
              </span>
            ))}
          </div>
        </section>
      )}
    </section>
  )
}
