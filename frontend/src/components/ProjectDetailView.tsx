import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  acceptProjectInvite,
  actionAllowed,
  addProjectAgent,
  archiveProject,
  cancelProjectInvite,
  createProjectFile,
  createProjectInvite,
  createProjectMemory,
  createProjectRepo,
  createProjectTask,
  declineProjectInvite,
  describeError,
  fetchProject,
  fetchProjectBrief,
  listProjectFiles,
  listProjectMemory,
  listProjectRepos,
  listProjectTasks,
  patchProject,
  patchProjectBrief,
  projectAgentsOf,
  projectIdOf,
  projectInvitesOf,
  projectMembersOf,
  removeProjectAgent,
  removeProjectMember,
  reopenProject,
  type Project,
  type ProjectAgent,
  type ProjectBrief,
  type ProjectFile,
  type ProjectInvite,
  type ProjectMemory,
  type ProjectRepo,
  type ProjectTask,
} from '../api/projects.ts'

type InviteAction = 'accept' | 'decline' | 'cancel'

type Props = {
  projectId: string
  onBack: () => void
  onOpenTask: (taskId: string) => void
  onCreateTask: (goal: string) => void
}

const EMPTY_FORM = {
  inviteUserId: '',
  inviteUsername: '',
  inviteRole: 'member',
  leadUserId: '',
  agentId: '',
  taskGoal: '',
  taskTitle: '',
  memoryTitle: '',
  memoryContent: '',
  repoUrl: '',
  repoName: '',
  filePath: '',
  fileTitle: '',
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

function statusLabel(status: string | undefined, archived?: boolean): string {
  if (archived || status === 'archived') return '已归档'
  if (status === 'active' || !status) return '进行中'
  return status
}

function statusTone(status: string | undefined, archived?: boolean): string {
  if (archived || status === 'archived') return 'cv-status--warning'
  if (status === 'active' || !status) return 'cv-status--success'
  return 'cv-status--info'
}

function inviteStatusLabel(status: string | undefined): string {
  if (status === 'accepted') return '已接受'
  if (status === 'declined') return '已拒绝'
  if (status === 'cancelled') return '已取消'
  if (status === 'expired') return '已过期'
  if (status === 'pending_owner' || status === 'awaiting_owner') return '待所有者确认'
  if (status === 'pending' || status === 'pending_invitee') return '待受邀人'
  return status || '未知状态'
}

function inviteStatusTone(status: string | undefined): string {
  if (status === 'accepted') return 'cv-status--success'
  if (status === 'declined' || status === 'cancelled' || status === 'expired') return 'cv-status--danger'
  if (status === 'pending_owner' || status === 'awaiting_owner') return 'cv-status--warning'
  return 'cv-status--info'
}

function inviteActions(invite: ProjectInvite): InviteAction[] {
  const record = invite as Record<string, unknown>
  for (const key of ['actions', 'available_actions']) {
    const value = record[key]
    if (Array.isArray(value)) {
      return (['accept', 'decline', 'cancel'] as const).filter((action) =>
        value.some((item) => String(item) === action),
      )
    }
  }
  const result: InviteAction[] = []
  if (record.can_accept === true) result.push('accept')
  if (record.can_decline === true) result.push('decline')
  if (record.can_cancel === true) result.push('cancel')
  return result
}

function memberCanRemove(member: Record<string, unknown>): boolean {
  if (typeof member.can_remove === 'boolean') return member.can_remove
  const actions = member.actions ?? member.available_actions
  return Array.isArray(actions) && actions.some((item) => String(item) === 'remove')
}

async function settle<T>(promise: Promise<T>): Promise<T | null> {
  try {
    return await promise
  } catch {
    return null
  }
}

export function ProjectDetailView({ projectId, onBack, onOpenTask, onCreateTask }: Props) {
  const [project, setProject] = useState<Project | null>(null)
  const [brief, setBrief] = useState<ProjectBrief | null>(null)
  const [memory, setMemory] = useState<ProjectMemory[]>([])
  const [repos, setRepos] = useState<ProjectRepo[]>([])
  const [files, setFiles] = useState<ProjectFile[]>([])
  const [tasks, setTasks] = useState<ProjectTask[]>([])
  const [invites, setInvites] = useState<ProjectInvite[]>([])
  const [members, setMembers] = useState<Project['members']>([])
  const [agents, setAgents] = useState<ProjectAgent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [briefContent, setBriefContent] = useState('')

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError(null)
      try {
        const nextProject = await fetchProject(projectId, signal)
        setProject(nextProject)
        setInvites(projectInvitesOf(nextProject))
        setMembers(projectMembersOf(nextProject))
        setAgents(projectAgentsOf(nextProject))
        const [nextBrief, nextMemory, nextRepos, nextFiles, nextTasks] = await Promise.all([
          settle(fetchProjectBrief(projectId, signal)),
          settle(listProjectMemory(projectId, signal)),
          settle(listProjectRepos(projectId, signal)),
          settle(listProjectFiles(projectId, signal)),
          settle(listProjectTasks(projectId, signal)),
        ])
        setBrief(nextBrief)
        setBriefContent(nextBrief?.content ?? '')
        setMemory(nextMemory ?? [])
        setRepos(nextRepos ?? [])
        setFiles(nextFiles ?? [])
        setTasks(nextTasks ?? [])
      } catch (caught) {
        if (caught instanceof DOMException && caught.name === 'AbortError') return
        setError(describeError(caught))
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [projectId],
  )

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const runAction = useCallback(
    async (action: () => Promise<unknown>, success: string) => {
      setSaving(true)
      setNotice(null)
      try {
        await action()
        setNotice(success)
        await load()
      } catch (caught) {
        setNotice(describeError(caught))
      } finally {
        setSaving(false)
      }
    },
    [load],
  )

  const submitInvite = (event: FormEvent) => {
    event.preventDefault()
    const payload: { user_id?: string; username?: string; role: string } = { role: form.inviteRole }
    if (form.inviteUserId.trim()) payload.user_id = form.inviteUserId.trim()
    if (form.inviteUsername.trim()) payload.username = form.inviteUsername.trim()
    void runAction(
      () => createProjectInvite(projectId, payload),
      '邀请已创建；请按后端返回的状态执行后续动作。',
    ).then(() => setForm((current) => ({ ...current, inviteUserId: '', inviteUsername: '' })))
  }

  const runInviteAction = (invite: ProjectInvite, action: InviteAction) => {
    if (!actionAllowed(invite, action)) return
    const label = action === 'accept' ? '接受' : action === 'decline' ? '拒绝' : '取消'
    void runAction(async () => {
      if (action === 'accept') await acceptProjectInvite(invite.invite_id)
      if (action === 'decline') await declineProjectInvite(invite.invite_id)
      if (action === 'cancel') await cancelProjectInvite(invite.invite_id)
    }, `邀请已${label}。`)
  }

  const submitLead = (event: FormEvent) => {
    event.preventDefault()
    const userId = form.leadUserId.trim()
    if (!userId) return
    void runAction(() => patchProject(projectId, { lead_user_id: userId }), '负责人已提交更新。').then(() =>
      setForm((current) => ({ ...current, leadUserId: '' })),
    )
  }

  const removeMember = (member: Record<string, unknown>) => {
    const userId = String(member.user_id ?? '')
    if (!userId) return
    void runAction(() => removeProjectMember(projectId, userId), '成员已移出项目。')
  }

  const addAgent = (event: FormEvent) => {
    event.preventDefault()
    const agentId = form.agentId.trim()
    if (!agentId) return
    void runAction(() => addProjectAgent(projectId, agentId), 'Agent 已加入项目。').then(() =>
      setForm((current) => ({ ...current, agentId: '' })),
    )
  }

  const removeAgent = (agent: ProjectAgent) => {
    void runAction(() => removeProjectAgent(projectId, agent.agent_id), 'Agent 已移出项目。')
  }

  const submitTask = (event: FormEvent) => {
    event.preventDefault()
    const goal = form.taskGoal.trim()
    if (!goal) return
    void runAction(
      () => createProjectTask(projectId, { goal, title: form.taskTitle.trim() || undefined }),
      '任务已加入项目。',
    ).then(() => setForm((current) => ({ ...current, taskGoal: '', taskTitle: '' })))
  }

  const saveBrief = (event: FormEvent) => {
    event.preventDefault()
    void runAction(
      () => patchProjectBrief(projectId, { content: briefContent }),
      '项目简报已保存。',
    )
  }

  const submitMemory = (event: FormEvent) => {
    event.preventDefault()
    if (!form.memoryContent.trim()) return
    void runAction(
      () =>
        createProjectMemory(projectId, {
          title: form.memoryTitle.trim() || undefined,
          content: form.memoryContent.trim(),
        }),
      '项目记忆已保存。',
    ).then(() => setForm((current) => ({ ...current, memoryTitle: '', memoryContent: '' })))
  }

  const submitRepo = (event: FormEvent) => {
    event.preventDefault()
    if (!form.repoUrl.trim()) return
    void runAction(
      () =>
        createProjectRepo(projectId, {
          url: form.repoUrl.trim(),
          name: form.repoName.trim() || undefined,
        }),
      '仓库索引已保存。',
    ).then(() => setForm((current) => ({ ...current, repoUrl: '', repoName: '' })))
  }

  const submitFile = (event: FormEvent) => {
    event.preventDefault()
    if (!form.filePath.trim()) return
    void runAction(
      () =>
        createProjectFile(projectId, {
          path: form.filePath.trim(),
          title: form.fileTitle.trim() || undefined,
        }),
      '文件索引已保存。',
    ).then(() => setForm((current) => ({ ...current, filePath: '', fileTitle: '' })))
  }

  const toggleArchive = () => {
    if (!project) return
    const archived = project.status === 'archived' || Boolean(project.archived_at)
    void runAction(
      () => (archived ? reopenProject(projectId) : archiveProject(projectId)),
      archived ? '项目已恢复。' : '项目已归档。',
    )
  }

  const archived = project?.status === 'archived' || Boolean(project?.archived_at)
  const projectKey = project ? projectIdOf(project) || projectId : projectId

  return (
    <section className="collab collab--detail-view" aria-label="项目详情">
      <header className="collab__head">
        <div>
          <h1 className="collab__title">{project?.name ?? '项目详情'}</h1>
          <p className="collab__meta cv-mono">{projectKey}</p>
        </div>
        <div className="collab__actions">
          <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={onBack}>
            返回项目列表
          </button>
          <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
            刷新
          </button>
          {project &&
            (archived
              ? actionAllowed(project, 'reopen') && (
                  <button className="cv-button cv-button--secondary cv-button--sm" type="button" disabled={saving} onClick={toggleArchive}>
                    恢复项目
                  </button>
                )
              : actionAllowed(project, 'archive') && (
                  <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={toggleArchive}>
                    归档项目
                  </button>
                ))}
        </div>
      </header>

      {error && <div className="cv-alert cv-alert--danger" role="alert">{error}</div>}
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}
      {loading && <p className="collab__hint">正在加载项目详情…</p>}

      {project && (
        <>
          <section className="collab__section">
            <h2 className="collab__section-title">项目信息</h2>
            <div className="collab__meta-grid">
              <div><span>状态</span><span className={`cv-status ${statusTone(project.status, archived)}`}><span className="cv-status__dot" />{statusLabel(project.status, archived)}</span></div>
              <div><span>负责人</span><span className="cv-mono">{project.lead_user_id || project.lead || '—'}</span></div>
              <div><span>成员数</span><span className="cv-mono">{project.member_count ?? (members ?? []).length ?? '—'}</span></div>
              <div><span>Agent 数</span><span className="cv-mono">{project.agent_count ?? agents.length ?? '—'}</span></div>
              <div><span>创建时间</span><span className="cv-mono">{timeOf(project.created_at)}</span></div>
              <div><span>更新时间</span><span className="cv-mono">{timeOf(project.updated_at)}</span></div>
            </div>
            {actionAllowed(project, 'edit') && (
              <form className="collab-form" onSubmit={submitLead}>
                <div className="collab__form-grid">
                  <label className="cv-field">
                    <span className="cv-field__label">设置负责人（用户 ID）</span>
                    <input
                      className="cv-input cv-mono"
                      value={form.leadUserId}
                      onChange={(event) => setForm({ ...form, leadUserId: event.target.value })}
                      placeholder="user-id"
                    />
                  </label>
                </div>
                <div className="collab__actions">
                  <button className="cv-button cv-button--primary" type="submit" disabled={saving || !form.leadUserId.trim()}>
                    保存负责人
                  </button>
                </div>
              </form>
            )}
          </section>

          {actionAllowed(project, 'invite') && (
            <section className="collab__section">
              <h2 className="collab__section-title">邀请成员</h2>
              <form className="collab-form" onSubmit={submitInvite}>
                <div className="collab__form-grid">
                  <label className="cv-field">
                    <span className="cv-field__label">用户 ID</span>
                    <input
                      className="cv-input cv-mono"
                      value={form.inviteUserId}
                      onChange={(event) => setForm({ ...form, inviteUserId: event.target.value })}
                      placeholder="user-id"
                    />
                  </label>
                  <label className="cv-field">
                    <span className="cv-field__label">或用户名</span>
                    <input
                      className="cv-input"
                      value={form.inviteUsername}
                      onChange={(event) => setForm({ ...form, inviteUsername: event.target.value })}
                    />
                  </label>
                  <div className="cv-field">
                    <span className="cv-field__label">项目角色</span>
                    <div className="cv-segmented" role="group" aria-label="项目角色">
                      {(['member', 'lead'] as const).map((role) => (
                        <button
                          key={role}
                          className={`cv-segmented__item ${form.inviteRole === role ? 'cv-segmented__item--active' : ''}`}
                          type="button"
                          aria-pressed={form.inviteRole === role}
                          onClick={() => setForm({ ...form, inviteRole: role })}
                        >
                          {role === 'lead' ? '负责人' : '成员'}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
                <div className="collab__actions">
                  <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
                    发送邀请
                  </button>
                </div>
              </form>
            </section>
          )}

          <section className="collab__section">
            <h2 className="collab__section-title">邀请状态</h2>
            {invites.length === 0 ? (
              <p className="collab__hint">没有后端返回的邀请记录。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead>
                    <tr><th>邀请</th><th>状态</th><th>时间</th><th>操作</th></tr>
                  </thead>
                  <tbody>
                    {invites.map((invite) => {
                      const actions = inviteActions(invite)
                      return (
                        <tr key={invite.invite_id}>
                          <td>
                            <div className="collab__primary">{invite.invitee_username || invite.invitee_user_id || '受邀用户'}</div>
                            <div className="collab__meta cv-mono">{invite.invite_id}</div>
                          </td>
                          <td>
                            <span className={`cv-status ${inviteStatusTone(invite.status)}`}>
                              <span className="cv-status__dot" />
                              {inviteStatusLabel(invite.status)}
                            </span>
                          </td>
                          <td className="cv-mono">{timeOf(invite.created_at)}</td>
                          <td>
                            <div className="cv-table__actions">
                              {actions.includes('accept') && (
                                <button className="cv-button cv-button--secondary cv-button--sm" type="button" disabled={saving} onClick={() => runInviteAction(invite, 'accept')}>接受</button>
                              )}
                              {actions.includes('decline') && (
                                <button className="cv-button cv-button--ghost cv-button--sm" type="button" disabled={saving} onClick={() => runInviteAction(invite, 'decline')}>拒绝</button>
                              )}
                              {actions.includes('cancel') && (
                                <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={() => runInviteAction(invite, 'cancel')}>取消</button>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">成员</h2>
            {(members?.length ?? 0) === 0 ? (
              <p className="collab__hint">没有后端返回的成员记录。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>成员</th><th>角色</th><th>加入时间</th><th>操作</th></tr></thead>
                  <tbody>
                    {(members ?? []).map((member) => {
                      const record = member as Record<string, unknown>
                      const userId = String(record.user_id ?? '')
                      return (
                        <tr key={userId}>
                          <td>
                            <div className="collab__primary">{String(record.display_name ?? record.username ?? userId)}</div>
                            <div className="collab__meta cv-mono">{userId}</div>
                          </td>
                          <td>{String(record.role ?? '成员')}</td>
                          <td className="cv-mono">{timeOf(typeof record.joined_at === 'string' ? record.joined_at : null)}</td>
                          <td>
                            <div className="cv-table__actions">
                              {record.can_leave === true && (
                                <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={() => removeMember(record)}>退出</button>
                              )}
                              {memberCanRemove(record) && (
                                <button className="cv-button cv-button--ghost cv-button--sm" type="button" disabled={saving} onClick={() => removeMember(record)}>移出</button>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {actionAllowed(project, 'add_agent') && (
            <section className="collab__section">
              <h2 className="collab__section-title">项目 Agent</h2>
              <form className="collab-form" onSubmit={addAgent}>
                <div className="collab__form-grid">
                  <label className="cv-field">
                    <span className="cv-field__label">Agent ID</span>
                    <input
                      className="cv-input cv-mono"
                      value={form.agentId}
                      onChange={(event) => setForm({ ...form, agentId: event.target.value })}
                      placeholder="agent-id"
                    />
                  </label>
                </div>
                <div className="collab__actions">
                  <button className="cv-button cv-button--primary" type="submit" disabled={saving || !form.agentId.trim()}>
                    加入项目
                  </button>
                </div>
              </form>
            </section>
          )}

          <section className="collab__section">
            <h2 className="collab__section-title">已加入的 Agent</h2>
            {agents.length === 0 ? (
              <p className="collab__hint">没有后端返回的 Agent 关联。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>Agent</th><th>角色</th><th>加入时间</th><th>操作</th></tr></thead>
                  <tbody>
                    {agents.map((agent) => (
                      <tr key={agent.agent_id}>
                        <td>
                          <div className="collab__primary">{agent.name || agent.agent_id}</div>
                          <div className="collab__meta cv-mono">{agent.agent_id}</div>
                        </td>
                        <td>{agent.role || '—'}</td>
                        <td className="cv-mono">{timeOf(agent.added_at)}</td>
                        <td>
                          <div className="cv-table__actions">
                            {actionAllowed(agent, 'remove') && (
                              <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={() => removeAgent(agent)}>移出</button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">项目任务</h2>
            <form className="collab-form" onSubmit={submitTask}>
              <div className="collab__form-grid">
                <label className="cv-field collab__field-wide">
                  <span className="cv-field__label">目标</span>
                  <textarea
                    className="cv-textarea"
                    rows={2}
                    value={form.taskGoal}
                    onChange={(event) => setForm({ ...form, taskGoal: event.target.value })}
                    required
                  />
                </label>
                <label className="cv-field">
                  <span className="cv-field__label">标题（可选）</span>
                  <input
                    className="cv-input"
                    value={form.taskTitle}
                    onChange={(event) => setForm({ ...form, taskTitle: event.target.value })}
                  />
                </label>
              </div>
              <div className="collab__actions">
                <button
                  className="cv-button cv-button--primary"
                  type="button"
                  disabled={!form.taskGoal.trim()}
                  onClick={() => onCreateTask(form.taskGoal.trim())}
                >
                  在任务页新建（预填）
                </button>
                <button className="cv-button cv-button--secondary" type="submit" disabled={saving || !form.taskGoal.trim()}>
                  添加到项目
                </button>
              </div>
            </form>
            {tasks.length === 0 ? (
              <p className="collab__hint">项目还没有任务。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>任务</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
                  <tbody>
                    {tasks.map((task) => (
                      <tr key={task.task_id}>
                        <td>
                          <div className="collab__primary">{task.title || task.goal}</div>
                          <div className="collab__meta cv-mono">{task.task_id}</div>
                        </td>
                        <td>
                          <span className={`cv-status ${task.status === 'succeeded' ? 'cv-status--success' : task.status === 'failed' ? 'cv-status--danger' : 'cv-status--info'}`}>
                            <span className="cv-status__dot" />
                            {task.status || '未知'}
                          </span>
                        </td>
                        <td className="cv-mono">{timeOf(task.created_at)}</td>
                        <td>
                          <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => onOpenTask(task.task_id)}>
                            打开
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">项目简报</h2>
            <form className="collab-form" onSubmit={saveBrief}>
              <label className="cv-field collab__field-wide">
                <span className="cv-field__label">简报内容</span>
                <textarea
                  className="cv-textarea"
                  rows={5}
                  value={briefContent}
                  onChange={(event) => setBriefContent(event.target.value)}
                />
              </label>
              {brief && <p className="collab__hint">版本 <span className="cv-mono">{brief.version ?? '—'}</span> · 更新于 <span className="cv-mono">{timeOf(brief.updated_at)}</span></p>}
              <div className="collab__actions">
                <button className="cv-button cv-button--primary" type="submit" disabled={saving}>保存简报</button>
              </div>
            </form>
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">项目记忆</h2>
            <form className="collab-form" onSubmit={submitMemory}>
              <div className="collab__form-grid">
                <label className="cv-field">
                  <span className="cv-field__label">标题（可选）</span>
                  <input className="cv-input" value={form.memoryTitle} onChange={(event) => setForm({ ...form, memoryTitle: event.target.value })} />
                </label>
                <label className="cv-field collab__field-wide">
                  <span className="cv-field__label">内容</span>
                  <textarea className="cv-textarea" rows={2} value={form.memoryContent} onChange={(event) => setForm({ ...form, memoryContent: event.target.value })} required />
                </label>
              </div>
              <div className="collab__actions">
                <button className="cv-button cv-button--primary" type="submit" disabled={saving}>添加记忆</button>
              </div>
            </form>
            {memory.length === 0 ? (
              <p className="collab__hint">没有后端返回的记忆条目。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>条目</th><th>内容</th><th>时间</th></tr></thead>
                  <tbody>
                    {memory.map((item) => (
                      <tr key={item.memory_id}>
                        <td>
                          <div className="collab__primary">{item.title || '记忆条目'}</div>
                          <div className="collab__meta cv-mono">{item.memory_id}</div>
                        </td>
                        <td className="collab__long">{item.content}</td>
                        <td className="cv-mono">{timeOf(item.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">代码仓库</h2>
            <form className="collab-form" onSubmit={submitRepo}>
              <div className="collab__form-grid">
                <label className="cv-field">
                  <span className="cv-field__label">仓库地址</span>
                  <input className="cv-input cv-mono" value={form.repoUrl} onChange={(event) => setForm({ ...form, repoUrl: event.target.value })} placeholder="https://..." required />
                </label>
                <label className="cv-field">
                  <span className="cv-field__label">名称（可选）</span>
                  <input className="cv-input" value={form.repoName} onChange={(event) => setForm({ ...form, repoName: event.target.value })} />
                </label>
              </div>
              <div className="collab__actions">
                <button className="cv-button cv-button--primary" type="submit" disabled={saving}>添加仓库</button>
              </div>
            </form>
            {repos.length === 0 ? (
              <p className="collab__hint">没有后端返回的仓库索引。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>仓库</th><th>默认分支</th><th>创建时间</th></tr></thead>
                  <tbody>
                    {repos.map((repo) => (
                      <tr key={repo.repo_id}>
                        <td>
                          <div className="collab__primary">{repo.name || repo.url}</div>
                          <div className="collab__meta cv-mono">{repo.url}</div>
                        </td>
                        <td className="cv-mono">{repo.default_branch || '—'}</td>
                        <td className="cv-mono">{timeOf(repo.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="collab__section">
            <h2 className="collab__section-title">文件索引</h2>
            <form className="collab-form" onSubmit={submitFile}>
              <div className="collab__form-grid">
                <label className="cv-field">
                  <span className="cv-field__label">路径</span>
                  <input className="cv-input cv-mono" value={form.filePath} onChange={(event) => setForm({ ...form, filePath: event.target.value })} placeholder="docs/brief.md" required />
                </label>
                <label className="cv-field">
                  <span className="cv-field__label">标题（可选）</span>
                  <input className="cv-input" value={form.fileTitle} onChange={(event) => setForm({ ...form, fileTitle: event.target.value })} />
                </label>
              </div>
              <div className="collab__actions">
                <button className="cv-button cv-button--primary" type="submit" disabled={saving}>添加索引</button>
              </div>
            </form>
            {files.length === 0 ? (
              <p className="collab__hint">没有后端返回的文件索引。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead><tr><th>文件</th><th>路径</th><th>创建时间</th></tr></thead>
                  <tbody>
                    {files.map((file) => (
                      <tr key={file.file_id}>
                        <td>
                          <div className="collab__primary">{file.title || file.path}</div>
                          <div className="collab__meta cv-mono">{file.file_id}</div>
                        </td>
                        <td className="cv-mono">{file.path}</td>
                        <td className="cv-mono">{timeOf(file.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </section>
  )
}
