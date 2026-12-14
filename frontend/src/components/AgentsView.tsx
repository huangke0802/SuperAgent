import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  acceptAgentInvite,
  actionAllowed,
  agentInvitesOf,
  agentMembersOf,
  canInviteAgent,
  cancelAgentInvite,
  confirmAgentInvite,
  createAgent,
  createAgentInvite,
  declineAgentInvite,
  describeError,
  fetchAgent,
  isPersonalAgent,
  listAgentMembers,
  listAgents,
  removeAgentMember,
  type Agent,
  type AgentInvite,
  type AgentInvitePayload,
  type AgentMember,
} from '../api/agents.ts'
import type { AuthIdentity } from '../api/auth.ts'

type InviteAction = 'confirm' | 'accept' | 'decline' | 'cancel'

const EMPTY_AGENT = {
  name: '',
  role_description: '',
  persona: '',
}

const EMPTY_INVITE = {
  user_id: '',
  username: '',
  role: 'member',
}

function inviteStatusLabel(status: string | undefined): string {
  switch (status) {
    case 'pending_owner':
    case 'awaiting_owner':
      return '待所有者确认'
    case 'pending_invitee':
    case 'pending':
      return '待受邀人'
    case 'accepted':
      return '已接受'
    case 'declined':
      return '已拒绝'
    case 'cancelled':
      return '已取消'
    case 'expired':
      return '已过期'
    default:
      return status || '未知状态'
  }
}

function inviteStatusTone(status: string | undefined): string {
  if (status === 'accepted') return 'cv-status--success'
  if (status === 'declined' || status === 'cancelled' || status === 'expired') return 'cv-status--danger'
  if (status === 'pending_owner' || status === 'awaiting_owner') return 'cv-status--warning'
  return 'cv-status--info'
}

function inviteActions(invite: AgentInvite): InviteAction[] {
  const record = invite as Record<string, unknown>
  for (const key of ['actions', 'available_actions']) {
    const value = record[key]
    if (Array.isArray(value)) {
      return (['confirm', 'accept', 'decline', 'cancel'] as const).filter((action) =>
        value.some((item) => String(item) === action),
      )
    }
  }
  const result: InviteAction[] = []
  if (record.can_confirm === true) result.push('confirm')
  if (record.can_accept === true) result.push('accept')
  if (record.can_decline === true) result.push('decline')
  if (record.can_cancel === true) result.push('cancel')
  return result
}

function memberCanRemove(member: AgentMember): boolean {
  if (typeof member.can_remove === 'boolean') return member.can_remove
  const actions = (member.actions ?? (member as Record<string, unknown>).available_actions) as
    | unknown[]
    | undefined
  return Array.isArray(actions) && actions.some((item) => String(item) === 'remove')
}

function memberCanLeave(member: AgentMember, currentUserId: string): boolean {
  if (member.user_id !== currentUserId) return false
  if (typeof member.can_leave === 'boolean') return member.can_leave
  const actions = (member.actions ?? (member as Record<string, unknown>).available_actions) as
    | unknown[]
    | undefined
  if (Array.isArray(actions)) return actions.some((item) => String(item) === 'leave')
  return true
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

export function AgentsView({ identity }: { identity: AuthIdentity }) {
  const [agents, setAgents] = useState<Agent[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [createForm, setCreateForm] = useState(EMPTY_AGENT)
  const [saving, setSaving] = useState(false)

  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [invites, setInvites] = useState<AgentInvite[]>([])
  const [members, setMembers] = useState<AgentMember[]>([])
  const [inviting, setInviting] = useState(false)
  const [inviteForm, setInviteForm] = useState(EMPTY_INVITE)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const data = await listAgents(signal)
      setAgents(data.agents)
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

  const loadMembers = useCallback(async (agentId: string) => {
    try {
      setMembers(await listAgentMembers(agentId))
    } catch (caught) {
      setDetailError(describeError(caught))
    }
  }, [])

  const openAgent = useCallback(
    async (agent: Agent) => {
      setSelectedId(agent.agent_id)
      setDetailError(null)
      setNotice(null)
      setDetailLoading(true)
      setInvites(agentInvitesOf(agent))
      setMembers(agentMembersOf(agent))
      setInviting(false)
      try {
        const detail = await fetchAgent(agent.agent_id)
        setInvites(agentInvitesOf(detail.agent).length ? agentInvitesOf(detail.agent) : agentInvitesOf(detail))
        setMembers(agentMembersOf(detail).length ? agentMembersOf(detail) : agentMembersOf(detail.agent))
        await loadMembers(agent.agent_id)
      } catch (caught) {
        setDetailError(describeError(caught))
      } finally {
        setDetailLoading(false)
      }
    },
    [loadMembers],
  )

  const refreshSelected = useCallback(async () => {
    if (!selectedId) return
    const current = agents.find((agent) => agent.agent_id === selectedId)
    await openAgent(current ?? ({ agent_id: selectedId, kind: 'standard' } as Agent))
    await load()
  }, [agents, load, loadMembers, openAgent, selectedId])

  const submitAgent = async (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setNotice(null)
    try {
      const created = await createAgent({
        name: createForm.name.trim(),
        role_description: createForm.role_description.trim(),
        persona: createForm.persona.trim(),
        model_mode: 'default',
        skill_ids: [],
        connectors: [],
      })
      setNotice(`普通 Agent「${created.agent.name}」已创建。`)
      setCreating(false)
      setCreateForm(EMPTY_AGENT)
      await load()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const submitInvite = async (event: FormEvent) => {
    event.preventDefault()
    if (!selectedId) return
    setSaving(true)
    setNotice(null)
    try {
      const payload: AgentInvitePayload = { role: inviteForm.role }
      if (inviteForm.user_id.trim()) payload.user_id = inviteForm.user_id.trim()
      if (inviteForm.username.trim()) payload.username = inviteForm.username.trim()
      await createAgentInvite(selectedId, payload)
      setNotice('邀请已创建；后续动作以邀请状态为准。')
      setInviteForm(EMPTY_INVITE)
      setInviting(false)
      await refreshSelected()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const runInviteAction = async (invite: AgentInvite, action: InviteAction) => {
    if (!actionAllowed(invite, action)) return
    setSaving(true)
    setNotice(null)
    try {
      if (action === 'confirm') await confirmAgentInvite(invite.invite_id)
      if (action === 'accept') await acceptAgentInvite(invite.invite_id)
      if (action === 'decline') await declineAgentInvite(invite.invite_id)
      if (action === 'cancel') await cancelAgentInvite(invite.invite_id)
      setNotice(`邀请已${action === 'confirm' ? '确认' : action === 'accept' ? '接受' : action === 'decline' ? '拒绝' : '取消'}。`)
      await refreshSelected()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const removeMember = async (member: AgentMember) => {
    if (!selectedId) return
    setSaving(true)
    setNotice(null)
    try {
      await removeAgentMember(selectedId, member.user_id)
      setNotice(`已移除成员 ${member.display_name || member.username || member.user_id}。`)
      await refreshSelected()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const selected = agents.find((agent) => agent.agent_id === selectedId) ?? null
  const selectedIsPersonal = selected ? isPersonalAgent(selected, identity.user_id) : false

  return (
    <section className="collab" aria-label="Agent 管理">
      <header className="collab__head">
        <div>
          <h1 className="collab__title">Agent 管理</h1>
          <p className="collab__sub">普通 Agent 与协作邀请。个人 SuperAgent 不提供邀请入口。</p>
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
            {creating ? '收起表单' : '+ 新建 Agent'}
          </button>
        </div>
      </header>

      {error && <div className="cv-alert cv-alert--danger" role="alert">{error}</div>}
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      {creating && (
        <form className="collab-form" onSubmit={(event) => void submitAgent(event)}>
          <h2 className="collab__section-title">新建普通 Agent</h2>
          <div className="collab__form-grid">
            <label className="cv-field">
              <span className="cv-field__label">名称</span>
              <input
                className="cv-input"
                value={createForm.name}
                maxLength={120}
                onChange={(event) => setCreateForm({ ...createForm, name: event.target.value })}
                required
              />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">职责描述</span>
              <input
                className="cv-input"
                value={createForm.role_description}
                maxLength={300}
                onChange={(event) => setCreateForm({ ...createForm, role_description: event.target.value })}
              />
            </label>
            <label className="cv-field collab__field-wide">
              <span className="cv-field__label">人格设定</span>
              <textarea
                className="cv-textarea"
                rows={3}
                value={createForm.persona}
                onChange={(event) => setCreateForm({ ...createForm, persona: event.target.value })}
              />
            </label>
          </div>
          <div className="collab__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={() => setCreating(false)}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
              {saving ? '创建中…' : '创建 Agent'}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <p className="collab__hint">正在加载 Agent…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
          <table className="cv-table collab__table">
            <thead>
              <tr>
                <th>Agent</th>
                <th>类型</th>
                <th>会话</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((agent) => {
                const personal = isPersonalAgent(agent, identity.user_id)
                const canInvite = canInviteAgent(agent, identity.user_id)
                return (
                  <tr key={agent.agent_id}>
                    <td>
                      <div className="collab__primary">{agent.name}</div>
                      <div className="collab__meta cv-mono">{agent.agent_id}</div>
                      {agent.role_description && <div className="collab__meta">{agent.role_description}</div>}
                    </td>
                    <td>
                      <div>{agent.kind === 'super' ? 'SuperAgent' : '普通 Agent'}</div>
                      {personal && <span className="cv-tag cv-tag--neutral">个人</span>}
                    </td>
                    <td className="cv-mono">{timeOf(agent.current_session?.updated_at)}</td>
                    <td>
                      <div className="cv-table__actions">
                        <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => void openAgent(agent)}>
                          详情
                        </button>
                        {canInvite && (
                          <button
                            className="cv-button cv-button--secondary cv-button--sm"
                            type="button"
                            onClick={() => {
                              setSelectedId(agent.agent_id)
                              setInviting(true)
                            }}
                          >
                            邀请
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {agents.length === 0 && <p className="collab__empty">还没有 Agent。普通 Agent 可从这里创建。</p>}
        </div>
      )}

      {selected && (
        <section className="collab-detail" aria-label="Agent 详情">
          <header className="collab__head">
            <div>
              <h2 className="collab__section-title">{selected.name}</h2>
              <p className="collab__meta cv-mono">{selected.agent_id}</p>
            </div>
            <div className="collab__actions">
              <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => setSelectedId(null)}>
                关闭
              </button>
              {canInviteAgent(selected, identity.user_id) && (
                <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => setInviting((open) => !open)}>
                  {inviting ? '收起邀请' : '邀请成员'}
                </button>
              )}
            </div>
          </header>

          {detailError && <div className="cv-alert cv-alert--danger" role="alert">{detailError}</div>}
          {detailLoading && <p className="collab__hint">正在加载成员与邀请…</p>}

          {inviting && !selectedIsPersonal && canInviteAgent(selected, identity.user_id) && (
            <form className="collab-form" onSubmit={(event) => void submitInvite(event)}>
              <h3 className="collab__section-title">邀请成员</h3>
              <div className="collab__form-grid">
                <label className="cv-field">
                  <span className="cv-field__label">用户 ID</span>
                  <input
                    className="cv-input cv-mono"
                    value={inviteForm.user_id}
                    onChange={(event) => setInviteForm({ ...inviteForm, user_id: event.target.value })}
                    placeholder="user-id"
                  />
                </label>
                <label className="cv-field">
                  <span className="cv-field__label">或用户名</span>
                  <input
                    className="cv-input"
                    value={inviteForm.username}
                    onChange={(event) => setInviteForm({ ...inviteForm, username: event.target.value })}
                  />
                </label>
                <div className="cv-field">
                  <span className="cv-field__label">角色</span>
                  <div className="cv-segmented" role="group" aria-label="Agent 邀请角色">
                    {(['member', 'owner'] as const).map((role) => (
                      <button
                        key={role}
                        className={`cv-segmented__item ${inviteForm.role === role ? 'cv-segmented__item--active' : ''}`}
                        type="button"
                        aria-pressed={inviteForm.role === role}
                        onClick={() => setInviteForm({ ...inviteForm, role })}
                      >
                        {role === 'owner' ? '所有者' : '成员'}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
              <div className="collab__actions">
                <button className="cv-button cv-button--secondary" type="button" onClick={() => setInviting(false)}>
                  取消
                </button>
                <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
                  {saving ? '发送中…' : '发送邀请'}
                </button>
              </div>
            </form>
          )}

          <section className="collab__section">
            <h3 className="collab__section-title">邀请状态</h3>
            {invites.length === 0 ? (
              <p className="collab__hint">没有后端返回的邀请记录。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead>
                    <tr>
                      <th>邀请</th>
                      <th>状态</th>
                      <th>时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {invites.map((invite) => {
                      const actions = inviteActions(invite)
                      return (
                        <tr key={invite.invite_id}>
                          <td>
                            <div className="collab__primary">
                              {invite.invitee_username || invite.invitee_user_id || '受邀用户'}
                            </div>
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
                              {actions.includes('confirm') && (
                                <button className="cv-button cv-button--secondary cv-button--sm" type="button" disabled={saving} onClick={() => void runInviteAction(invite, 'confirm')}>
                                  确认
                                </button>
                              )}
                              {actions.includes('accept') && (
                                <button className="cv-button cv-button--secondary cv-button--sm" type="button" disabled={saving} onClick={() => void runInviteAction(invite, 'accept')}>
                                  接受
                                </button>
                              )}
                              {actions.includes('decline') && (
                                <button className="cv-button cv-button--ghost cv-button--sm" type="button" disabled={saving} onClick={() => void runInviteAction(invite, 'decline')}>
                                  拒绝
                                </button>
                              )}
                              {actions.includes('cancel') && (
                                <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={() => void runInviteAction(invite, 'cancel')}>
                                  取消
                                </button>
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
            <h3 className="collab__section-title">成员</h3>
            {members.length === 0 ? (
              <p className="collab__hint">没有后端返回的成员记录。</p>
            ) : (
              <div className="cv-table-wrap cv-scrollbar-thin collab__table-wrap">
                <table className="cv-table collab__table">
                  <thead>
                    <tr>
                      <th>成员</th>
                      <th>角色</th>
                      <th>加入时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {members.map((member) => (
                      <tr key={member.user_id}>
                        <td>
                          <div className="collab__primary">{member.display_name || member.username || member.user_id}</div>
                          <div className="collab__meta cv-mono">{member.user_id}</div>
                        </td>
                        <td>{member.role === 'owner' ? '所有者' : member.role || '成员'}</td>
                        <td className="cv-mono">{timeOf(member.joined_at)}</td>
                        <td>
                          <div className="cv-table__actions">
                            {memberCanLeave(member, identity.user_id) && (
                              <button className="cv-button cv-button--danger cv-button--sm" type="button" disabled={saving} onClick={() => void removeMember(member)}>
                                退出
                              </button>
                            )}
                            {memberCanRemove(member) && (
                              <button className="cv-button cv-button--ghost cv-button--sm" type="button" disabled={saving} onClick={() => void removeMember(member)}>
                                移出
                              </button>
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
        </section>
      )}
    </section>
  )
}
