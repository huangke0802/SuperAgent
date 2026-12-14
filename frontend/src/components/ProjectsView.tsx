import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  createProject,
  describeError,
  listProjects,
  projectIdOf,
  type Project,
} from '../api/projects.ts'

function statusLabel(status: string | undefined): string {
  if (status === 'archived') return '已归档'
  if (status === 'active' || !status) return '进行中'
  return status
}

function statusTone(status: string | undefined): string {
  if (status === 'archived') return 'cv-status--warning'
  if (status === 'active' || !status) return 'cv-status--success'
  return 'cv-status--info'
}

function timeOf(value: string | null | undefined): string {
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

export function ProjectsView({ onOpenProject }: { onOpenProject: (projectId: string) => void }) {
  const [projects, setProjects] = useState<Project[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [form, setForm] = useState({ name: '', description: '' })
  const [saving, setSaving] = useState(false)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      setProjects(await listProjects(signal))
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

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setNotice(null)
    try {
      const project = await createProject({
        name: form.name.trim(),
        description: form.description.trim(),
      })
      setNotice(`项目「${project.name}」已创建。`)
      setCreating(false)
      setForm({ name: '', description: '' })
      await load()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="collab" aria-label="项目">
      <header className="collab__head">
        <div>
          <h1 className="collab__title">项目</h1>
          <p className="collab__sub">项目资料、成员、Agent、任务与简报都以后端返回的状态为准。</p>
        </div>
        <div className="collab__actions">
          <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
            刷新
          </button>
          <button
            className="cv-button cv-button--primary cv-button--sm"
            type="button"
            onClick={() => {
              setCreating((open) => !open)
              setNotice(null)
            }}
          >
            {creating ? '收起表单' : '+ 新建项目'}
          </button>
        </div>
      </header>

      {error && <div className="cv-alert cv-alert--danger" role="alert">{error}</div>}
      {notice && <div className="cv-alert" role="status">{notice}</div>}

      {creating && (
        <form className="collab-form" onSubmit={(event) => void submit(event)}>
          <h2 className="collab__section-title">新建项目</h2>
          <div className="collab__form-grid">
            <label className="cv-field">
              <span className="cv-field__label">项目名称</span>
              <input
                className="cv-input"
                value={form.name}
                maxLength={150}
                onChange={(event) => setForm({ ...form, name: event.target.value })}
                required
              />
            </label>
            <label className="cv-field collab__field-wide">
              <span className="cv-field__label">描述</span>
              <textarea
                className="cv-textarea"
                rows={3}
                value={form.description}
                onChange={(event) => setForm({ ...form, description: event.target.value })}
              />
            </label>
          </div>
          <div className="collab__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={() => setCreating(false)}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
              {saving ? '创建中…' : '创建项目'}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <p className="collab__hint">正在加载项目…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
          <table className="cv-table collab__table">
            <thead>
              <tr>
                <th>项目</th>
                <th>负责人</th>
                <th>成员 / Agent</th>
                <th>状态</th>
                <th>更新时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {projects.map((project) => {
                const id = projectIdOf(project)
                return (
                  <tr key={id}>
                    <td>
                      <div className="collab__primary">{project.name}</div>
                      <div className="collab__meta">{project.description || '—'}</div>
                      <div className="collab__meta cv-mono">{id}</div>
                    </td>
                    <td className="cv-mono">{project.lead_user_id || project.lead || '—'}</td>
                    <td className="cv-mono">
                      {project.member_count ?? '—'} / {project.agent_count ?? '—'}
                    </td>
                    <td>
                      <span className={`cv-status ${statusTone(project.status)}`}>
                        <span className="cv-status__dot" />
                        {statusLabel(project.status)}
                      </span>
                    </td>
                    <td className="cv-mono">{timeOf(project.updated_at)}</td>
                    <td>
                      <button
                        className="cv-button cv-button--secondary cv-button--sm"
                        type="button"
                        onClick={() => onOpenProject(id)}
                        disabled={!id}
                      >
                        打开
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {projects.length === 0 && <p className="collab__empty">还没有项目。创建后才会有成员与任务。</p>}
        </div>
      )}
    </section>
  )
}
