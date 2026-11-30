import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import {
  createSkill,
  deleteSkill,
  describeError,
  fetchSkill,
  listSkills,
  updateSkill,
  type SkillPayload,
  type SkillSummary,
} from '../api/skills'

type FormPanel = 'none' | 'create' | 'edit'

const EMPTY_FORM: SkillPayload = { name: '', description: '', content: '' }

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
    second: '2-digit',
  })
}

export function SkillsView() {
  const [skills, setSkills] = useState<SkillSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [panel, setPanel] = useState<FormPanel>('none')
  const [form, setForm] = useState<SkillPayload>(EMPTY_FORM)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [formLoading, setFormLoading] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const [detail, setDetail] = useState<SkillSummary | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [deleteTarget, setDeleteTarget] = useState<SkillSummary | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  const detailRequest = useRef(0)
  const editRequest = useRef(0)

  const loadSkills = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setLoadError(null)
    try {
      setSkills(await listSkills(signal))
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      setLoadError(describeError(error))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void loadSkills(controller.signal)
    return () => controller.abort()
  }, [loadSkills])

  const closeDetail = useCallback(() => {
    detailRequest.current += 1
    setDetail(null)
    setDetailLoading(false)
    setDetailError(null)
  }, [])

  const openCreate = useCallback(() => {
    editRequest.current += 1
    closeDetail()
    setForm(EMPTY_FORM)
    setEditingId(null)
    setFormLoading(false)
    setFormError(null)
    setNotice(null)
    setPanel('create')
  }, [closeDetail])

  const openDetail = useCallback(
    async (skill: SkillSummary) => {
      const request = ++detailRequest.current
      editRequest.current += 1
      setPanel('none')
      setFormError(null)
      setDetail({ ...skill })
      setDetailLoading(true)
      setDetailError(null)
      try {
        const full = await fetchSkill(skill.skill_id)
        if (request === detailRequest.current) setDetail(full)
      } catch (error) {
        if (request === detailRequest.current) {
          setDetail(null)
          setDetailError(describeError(error))
        }
      } finally {
        if (request === detailRequest.current) setDetailLoading(false)
      }
    },
    [],
  )

  const openEdit = useCallback(
    async (skill: SkillSummary) => {
      const request = ++editRequest.current
      closeDetail()
      setForm({
        name: skill.name,
        description: skill.description,
        content: skill.content ?? '',
      })
      setEditingId(skill.skill_id)
      setFormError(null)
      setNotice(null)
      setPanel('edit')
      setFormLoading(true)
      try {
        const full = await fetchSkill(skill.skill_id)
        if (request === editRequest.current) {
          setForm({ name: full.name, description: full.description, content: full.content })
        }
      } catch (error) {
        if (request === editRequest.current) setFormError(describeError(error))
      } finally {
        if (request === editRequest.current) setFormLoading(false)
      }
    },
    [closeDetail],
  )

  const updateForm = (field: keyof SkillPayload, value: string) => {
    setForm((previous) => ({ ...previous, [field]: value }))
  }

  const saveSkill = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (saving || formLoading || !form.name.trim() || !form.content.trim()) return
    setSaving(true)
    setFormError(null)
    const payload: SkillPayload = {
      name: form.name.trim(),
      description: form.description,
      content: form.content,
    }
    try {
      const saved =
        panel === 'edit' && editingId
          ? await updateSkill(editingId, payload)
          : await createSkill(payload)
      await loadSkills()
      setDetail(saved)
      setDetailLoading(false)
      setDetailError(null)
      setEditingId(null)
      setPanel('none')
      setNotice(`已保存 Skill「${saved.name}」`)
    } catch (error) {
      setFormError(describeError(error))
    } finally {
      setSaving(false)
    }
  }

  const confirmDelete = async () => {
    if (!deleteTarget || deleting) return
    const target = deleteTarget
    setDeleting(true)
    setDeleteError(null)
    try {
      await deleteSkill(target.skill_id)
      await loadSkills()
      if (detail?.skill_id === target.skill_id) closeDetail()
      if (editingId === target.skill_id) {
        setPanel('none')
        setEditingId(null)
      }
      setDeleteTarget(null)
      setNotice(`已删除 Skill「${target.name}」`)
    } catch (error) {
      setDeleteError(describeError(error))
    } finally {
      setDeleting(false)
    }
  }

  const statusTone = loading ? 'info' : loadError ? 'danger' : 'success'
  const statusLabel = loading ? '加载中' : loadError ? '加载失败' : '已加载'

  return (
    <div className="skills">
      <div className="skills__head">
        <h2 className="skills__title">Skill 管理</h2>
        <p className="skills__sub">Skill 管理，运行时加载将在后续课程实现。</p>
      </div>

      {notice && (
        <div className="cv-alert skills__alert" role="status">
          {notice}
        </div>
      )}
      {loadError && (
        <div className="cv-alert cv-alert--danger cv-alert--multiline skills__alert" role="alert">
          {loadError}
        </div>
      )}

      <section className="skills__section cv-card cv-card--panel">
        <div className="skills__section-head">
          <div className="skills__section-title">
            <h3 className="skills__heading">Skill 列表</h3>
            <span className={`cv-status cv-status--${statusTone}`} role="status">
              <span className="cv-status__dot" aria-hidden="true" />
              <span className="cv-status__label">{statusLabel}</span>
            </span>
          </div>
          <div className="skills__section-actions">
            <span className="cv-field__helper">
              共 <span className="cv-mono">{skills.length}</span> 项
            </span>
            {panel === 'none' && (
              <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openCreate}>
                新建 Skill
              </button>
            )}
          </div>
        </div>

        {(panel === 'create' || panel === 'edit') && (
          <form className="skills__form" onSubmit={(event) => void saveSkill(event)}>
            <div className="skills__form-head">
              <h4 className="models__section-title">{panel === 'create' ? '新建 Skill' : '编辑 Skill'}</h4>
              <span className="cv-field__helper">内容按纯文本保存，保存后刷新列表。</span>
            </div>
            <label className="cv-field">
              <span className="cv-field__label">名称</span>
              <input
                className="cv-input"
                value={form.name}
                required
                maxLength={120}
                disabled={formLoading || saving}
                onChange={(event) => updateForm('name', event.target.value)}
              />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">描述</span>
              <input
                className="cv-input"
                value={form.description}
                maxLength={500}
                disabled={formLoading || saving}
                onChange={(event) => updateForm('description', event.target.value)}
              />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">内容（Markdown 纯文本）</span>
              <textarea
                className="cv-textarea skills__content-input"
                value={form.content}
                required
                rows={8}
                disabled={formLoading || saving}
                onChange={(event) => updateForm('content', event.target.value)}
              />
            </label>
            {formError && (
              <div className="cv-alert cv-alert--danger cv-alert--multiline skills__alert" role="alert">
                {formError}
              </div>
            )}
            <div className="skills__form-actions">
              <button
                className="cv-button cv-button--ghost"
                type="button"
                disabled={saving}
                onClick={() => {
                  editRequest.current += 1
                  setPanel('none')
                  setFormError(null)
                }}
              >
                取消
              </button>
              <button className="cv-button cv-button--primary" type="submit" disabled={formLoading || saving}>
                {saving ? '保存中…' : '保存'}
              </button>
            </div>
          </form>
        )}

        {detail && (
          <section className="skills__detail">
            <div className="skills__detail-head">
              <div className="skills__detail-title">
                <button
                  className="cv-icon-button"
                  type="button"
                  aria-label="关闭 Skill 详情"
                  title="关闭 Skill 详情"
                  onClick={closeDetail}
                >
                  ←
                </button>
                <div>
                  <h4 className="models__section-title">{detail.name}</h4>
                  <p className="skills__detail-sub">
                    Skill ID <span className="cv-mono">{detail.skill_id}</span>
                  </p>
                </div>
              </div>
              <span className={`cv-status cv-status--${detailLoading ? 'info' : 'success'}`} role="status">
                <span className="cv-status__dot" aria-hidden="true" />
                <span className="cv-status__label">{detailLoading ? '读取详情中' : '已加载详情'}</span>
              </span>
            </div>
            {detailError && (
              <div className="cv-alert cv-alert--danger cv-alert--multiline skills__alert" role="alert">
                {detailError}
              </div>
            )}
            <p className="skills__detail-description">{detail.description || '—'}</p>
            <div className="skills__detail-meta">
              <span>创建于 <span className="cv-mono">{timeOf(detail.created_at)}</span></span>
              <span>更新于 <span className="cv-mono">{timeOf(detail.updated_at)}</span></span>
            </div>
            <div className="skills__detail-section">
              <span className="cv-field__label">内容（纯文本展示）</span>
              <pre className="skills__content cv-mono cv-scrollbar-thin">{detail.content ?? ''}</pre>
            </div>
            <div className="skills__detail-actions">
              <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void openEdit(detail)}>
                编辑
              </button>
              <button
                className="cv-button cv-button--danger cv-button--sm"
                type="button"
                onClick={() => setDeleteTarget(detail)}
              >
                删除
              </button>
            </div>
          </section>
        )}

        <div className="skills__table-wrap cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table">
            <thead>
              <tr>
                <th scope="col">名称</th>
                <th scope="col">描述</th>
                <th scope="col">Skill ID</th>
                <th scope="col">创建时间</th>
                <th scope="col">更新时间</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              {skills.length === 0 ? (
                <tr>
                  <td colSpan={6}>
                    <div className="skills__empty">{loading ? '正在读取 Skill…' : '暂无 Skill，请新建。'}</div>
                  </td>
                </tr>
              ) : (
                skills.map((skill) => (
                  <tr key={skill.skill_id}>
                    <td>{skill.name}</td>
                    <td className="skills__description">{skill.description || '—'}</td>
                    <td><span className="cv-mono">{skill.skill_id}</span></td>
                    <td><span className="cv-mono">{timeOf(skill.created_at)}</span></td>
                    <td><span className="cv-mono">{timeOf(skill.updated_at)}</span></td>
                    <td>
                      <div className="cv-table__actions">
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          onClick={() => void openDetail(skill)}
                        >
                          查看
                        </button>
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          onClick={() => void openEdit(skill)}
                        >
                          编辑
                        </button>
                        <button
                          className="cv-button cv-button--danger cv-button--sm"
                          type="button"
                          onClick={() => setDeleteTarget(skill)}
                        >
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {deleteTarget && (
        <div
          className="cv-dialog__overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !deleting) setDeleteTarget(null)
          }}
        >
          <div
            className="cv-dialog cv-dialog--sm"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-skill-title"
          >
            <div className="cv-dialog__header">
              <h3 className="cv-dialog__title" id="delete-skill-title">删除 Skill</h3>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              <p className="cv-dialog__description">
                将删除 <span className="cv-mono">{deleteTarget.name}</span>，此操作不可撤销。
              </p>
              {deleteError && (
                <div className="cv-alert cv-alert--danger cv-alert--multiline skills__alert" role="alert">
                  {deleteError}
                </div>
              )}
            </div>
            <div className="cv-dialog__footer">
              <button
                className="cv-button cv-button--ghost"
                type="button"
                disabled={deleting}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                className="cv-button cv-button--danger"
                type="button"
                disabled={deleting}
                onClick={() => void confirmDelete()}
              >
                {deleting ? '删除中…' : '删除'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
