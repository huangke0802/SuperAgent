import { useCallback, useEffect, useRef, useState, type MouseEvent } from 'react'
import { fetchMe, logout, type AuthIdentity } from './api/auth.ts'
import { PASSWORD_CHANGE_REQUIRED_EVENT, UNAUTHORIZED_EVENT } from './api/chat.ts'
import { clearLoginPrefill, rememberOrganization } from './auth-storage.ts'
import { AgentsView } from './components/AgentsView'
import { AutomationsView } from './components/AutomationsView'
import { ChatWorkspace } from './components/ChatWorkspace'
import { ConnectorsView } from './components/ConnectorsView'
import { CostView } from './components/CostView'
import { DeliverablesView } from './components/DeliverablesView'
import { InboxView } from './components/InboxView'
import { IntegrationsView } from './components/IntegrationsView'
import { LoginView } from './components/LoginView'
import { ModelsView } from './components/ModelsView'
import { PersonalSettingsView } from './components/PersonalSettingsView'
import { ProjectDetailView } from './components/ProjectDetailView'
import { ProjectsView } from './components/ProjectsView'
import { RegisterView } from './components/RegisterView'
import { SkillsView } from './components/SkillsView'
import { TasksView } from './components/TasksView'
import { UsersView } from './components/UsersView'
import { buildHref, navigate, useRoute } from './router.ts'

type ViewKey =
  | 'workspace'
  | 'tasks'
  | 'inbox'
  | 'projects'
  | 'cost'
  | 'automations'
  | 'deliverables'
  | 'connectors'
  | 'admin'

type AuthState =
  | { status: 'loading' }
  | { status: 'anonymous' }
  | { status: 'authenticated'; identity: AuthIdentity }

const NAV_ITEMS: { key: ViewKey; label: string }[] = [
  { key: 'workspace', label: '工作台' },
  { key: 'tasks', label: '任务' },
  { key: 'inbox', label: '收件箱' },
  { key: 'projects', label: '项目' },
  { key: 'cost', label: '成本' },
  { key: 'automations', label: '自动化' },
  { key: 'deliverables', label: '工作成果' },
]

const ADMIN_SECTIONS = [
  { key: 'overview', label: '使用概览' },
  { key: 'users', label: '用户与额度' },
  { key: 'agents', label: 'Agent 管理' },
  { key: 'models', label: '模型配置' },
  { key: 'skills', label: 'Skill 管理' },
  { key: 'integrations', label: '连接配置' },
  { key: 'connectors', label: '外部连接' },
  { key: 'usage', label: '用量' },
] as const

type AdminKey = (typeof ADMIN_SECTIONS)[number]['key']

const ADMIN_PLACEHOLDERS: Record<AdminKey, string> = {
  overview: '概览数据尚未实现，不展示示例统计。',
  users: '当前不提供用户管理。',
  agents: 'Agent 配置尚未实现，不展示虚构的 Agent 账号。',
  models: '模型配置尚未实现，不展示示例密钥或模型状态。',
  skills: 'Skill 管理，运行时加载将在后续课程实现。',
  integrations: '配置公司级 OAuth 应用与站点地址。',
  connectors: '配置外部 MCP 服务、个人授权与工具范围。',
  usage: '用量统计尚未实现；未知用量不会按零展示。',
}

function AdminView({ identity }: { identity: AuthIdentity }) {
  const [section, setSection] = useState<AdminKey>('overview')
  const current = ADMIN_SECTIONS.find((item) => item.key === section) ?? ADMIN_SECTIONS[0]
  const isAdmin = identity.is_admin

  return (
    <>
      <aside className="admin-side">
        <nav className="nav" aria-label="管理菜单">
          {ADMIN_SECTIONS.map((item) => (
            <button
              className={`nav__item ${item.key === section ? 'is-active' : ''}`}
              key={item.key}
              type="button"
              onClick={() => setSection(item.key)}
            >
              {item.label}
            </button>
          ))}
        </nav>
      </aside>
      <section className="admin" aria-label="管理">
        <div className="admin__head">
          <h1 className="admin__title">{current.label}</h1>
          <p className="admin__sub">
            {section === 'users'
              ? '创建用户、调整角色和状态，并按期望版本避免并发覆盖。'
              : section === 'agents'
                ? '普通 Agent 与协作邀请；个人 SuperAgent 不展示邀请入口。'
                : section === 'models'
                  ? '分别管理本机 CLI 引擎、模型服务和 CLI 绑定。'
                  : section === 'skills'
                    ? 'Skill 管理，运行时加载将在后续课程实现。'
                    : section === 'integrations'
                      ? '公司在外部系统上的应用；员工在「资源 → 连接」用本人账号授权。'
                      : section === 'connectors'
                        ? '配置 Streamable HTTP MCP、个人授权与工具发现。'
                        : '管理入口 · 尚未实现'}
          </p>
        </div>
        <div className="admin__body">
          {section === 'users' ? (
            <UsersView />
          ) : section === 'agents' ? (
            <AgentsView identity={identity} />
          ) : section === 'models' ? (
            <ModelsView />
          ) : section === 'skills' ? (
            <SkillsView />
          ) : section === 'integrations' ? (
            <IntegrationsView />
          ) : section === 'connectors' ? (
            <ConnectorsView isAdmin={isAdmin} />
          ) : section === 'overview' ? (
            <div className="placeholder-grid">
              {ADMIN_SECTIONS.filter((item) => item.key !== 'overview').map((item) => (
                <article className="panel-card" key={item.key}>
                  <h2>{item.label}</h2>
                  <p>尚未实现 · 不展示示例数据</p>
                </article>
              ))}
            </div>
          ) : (
            <div className="admin__empty">
              <p>{ADMIN_PLACEHOLDERS[section]}</p>
              <p className="demo-muted">后续课程接入真实数据与权限。</p>
            </div>
          )}
        </div>
      </section>
    </>
  )
}

export default function App() {
  const route = useRoute()
  const [auth, setAuth] = useState<AuthState>({ status: 'loading' })
  const [justChangedPassword, setJustChangedPassword] = useState(false)
  const [view, setView] = useState<ViewKey>('workspace')
  const [resourcesOpen, setResourcesOpen] = useState(false)
  const [taskGoal, setTaskGoal] = useState<string | null>(null)
  const [taskSourceSessionId, setTaskSourceSessionId] = useState<string | null>(null)
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null)
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null)
  const [sessionEpoch, setSessionEpoch] = useState(0)
  const identityKeyRef = useRef<string | null>(null)

  const resetSessionState = useCallback(() => {
    setView('workspace')
    setResourcesOpen(false)
    setTaskGoal(null)
    setTaskSourceSessionId(null)
    setSelectedTaskId(null)
    setSelectedProjectId(null)
    setSessionEpoch((epoch) => epoch + 1)
    clearLoginPrefill()
  }, [])

  useEffect(() => {
    let active = true
    fetchMe()
      .then((identity) => {
        if (!active) return
        rememberOrganization(identity.organization_slug)
        setAuth({ status: 'authenticated', identity })
      })
      .catch(() => {
        if (!active) return
        // Any failure means there is no usable session; the login page is safe.
        setAuth({ status: 'anonymous' })
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (auth.status !== 'authenticated') {
      identityKeyRef.current = null
      return
    }
    const key = `${auth.identity.organization_id}:${auth.identity.user_id}:${auth.identity.auth_version ?? ''}`
    if (identityKeyRef.current && identityKeyRef.current !== key) resetSessionState()
    identityKeyRef.current = key
  }, [auth, resetSessionState])

  useEffect(() => {
    if (
      justChangedPassword &&
      auth.status === 'authenticated' &&
      !auth.identity.must_change_password
    ) {
      setJustChangedPassword(false)
      navigate('/', { replace: true })
      return
    }
    if (auth.status === 'loading') return
    if (auth.status === 'anonymous') {
      if (route.name !== 'login' && route.name !== 'register') navigate('/login', { replace: true })
      return
    }
    if (auth.identity.must_change_password) {
      if (route.name !== 'profile') navigate('/settings/profile', { replace: true })
      return
    }
    if (route.name === 'login' || route.name === 'register') navigate('/', { replace: true })
  }, [auth, route.name, justChangedPassword])

  useEffect(() => {
    const onUnauthorized = () => {
      resetSessionState()
      setAuth({ status: 'anonymous' })
      navigate('/login', { replace: true })
    }
    const onPasswordChangeRequired = () => {
      setAuth((previous) =>
        previous.status === 'authenticated'
          ? {
              status: 'authenticated',
              identity: { ...previous.identity, must_change_password: true },
            }
          : previous,
      )
      navigate('/settings/profile', { replace: true })
    }
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    window.addEventListener(PASSWORD_CHANGE_REQUIRED_EVENT, onPasswordChangeRequired)
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
      window.removeEventListener(PASSWORD_CHANGE_REQUIRED_EVENT, onPasswordChangeRequired)
    }
  }, [resetSessionState])

  const markPasswordChanged = useCallback((identity: AuthIdentity) => {
    setAuth({ status: 'authenticated', identity })
    setJustChangedPassword(true)
  }, [])

  const openTask = useCallback((taskId: string) => {
    setSelectedTaskId(taskId)
    setView('tasks')
  }, [])

  const createTaskFromChat = useCallback((goal: string, sourceSessionId: string | null) => {
    setTaskGoal(goal)
    setTaskSourceSessionId(sourceSessionId)
    setSelectedTaskId(null)
    setView('tasks')
  }, [])

  const consumePrefill = useCallback(() => {
    setTaskGoal(null)
    setTaskSourceSessionId(null)
  }, [])

  const openProfile = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    navigate('/settings/profile')
  }

  const handleLogout = async () => {
    try {
      await logout()
    } finally {
      resetSessionState()
      setAuth({ status: 'anonymous' })
      navigate('/login', { replace: true })
    }
  }

  if (auth.status === 'loading') {
    return <div className="auth-loading">正在检查登录状态…</div>
  }

  if (route.name === 'login') {
    return (
      <LoginView
        onAuthenticated={(identity) => setAuth({ status: 'authenticated', identity })}
      />
    )
  }

  if (route.name === 'register') return <RegisterView />

  if (auth.status === 'anonymous') return null

  if (route.name === 'profile') {
    return (
      <PersonalSettingsView identity={auth.identity} onPasswordChanged={markPasswordChanged} />
    )
  }

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <a
            className="brand__home"
            href={buildHref('/')}
            aria-label="SuperAgent 工作台"
            onClick={(event) => {
              if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
                return
              event.preventDefault()
              setView('workspace')
            }}
          >
            <img
              className="brand__logo"
              src={`${import.meta.env.BASE_URL}superagent-logo.png`}
              alt="SuperAgent"
            />
          </a>
        </div>
        <nav className="topnav" aria-label="主导航">
          {NAV_ITEMS.map((item) => (
            <button
              className={`nav__item ${item.key === view ? 'is-active' : ''}`}
              key={item.key}
              type="button"
              aria-current={item.key === view ? 'page' : undefined}
              onClick={() => {
                setView(item.key)
                if (item.key === 'projects') setSelectedProjectId(null)
              }}
            >
              {item.label}
            </button>
          ))}
          <div
            className={`topmenu ${view === 'connectors' ? 'is-active' : ''} ${
              resourcesOpen ? 'is-open' : ''
            }`}
            onMouseLeave={() => setResourcesOpen(false)}
          >
            <button
              className="topmenu__btn"
              type="button"
              aria-haspopup="menu"
              aria-expanded={resourcesOpen}
              onClick={() => setResourcesOpen((open) => !open)}
            >
              资源
              {view === 'connectors' && <span className="topmenu__current">连接</span>}
              <span className="user__caret" aria-hidden="true" />
            </button>
            <div className="topmenu__panel" role="menu">
              <nav className="nav" aria-label="资源菜单">
                <button
                  className={`nav__item ${view === 'connectors' ? 'is-active' : ''}`}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setView('connectors')
                    setResourcesOpen(false)
                  }}
                >
                  <span className="nav__dot" />
                  连接
                </button>
              </nav>
            </div>
          </div>
          <button
            className={`topnav__admin ${view === 'admin' ? 'is-active' : ''}`}
            type="button"
            aria-current={view === 'admin' ? 'page' : undefined}
            onClick={() => setView('admin')}
          >
            管理
          </button>
        </nav>
        <div className="topbar__right topbar__account">
          <span className="topbar__identity">
            <span className="topbar__org">{auth.identity.organization_slug}</span>
            <span className="topbar__identity-separator"> / </span>
            {auth.identity.username}
          </span>
          <a
            className="cv-button cv-button--ghost cv-button--sm"
            href={buildHref('/settings/profile')}
            onClick={openProfile}
          >
            个人设置
          </a>
          <button
            className="cv-button cv-button--ghost cv-button--sm"
            type="button"
            onClick={handleLogout}
          >
            退出
          </button>
        </div>
      </header>
      <div
        className={`layout ${
          view === 'admin' ? 'layout--admin' : view === 'workspace' ? '' : 'layout--wide'
        }`}
      >
        {view === 'workspace' && (
          <ChatWorkspace
            key={sessionEpoch}
            onCreateTask={createTaskFromChat}
            onOpenTask={openTask}
          />
        )}
        {view === 'tasks' && (
          <TasksView
            prefill={taskGoal}
            sourceSessionId={taskSourceSessionId}
            onPrefillUsed={consumePrefill}
            initialTaskId={selectedTaskId}
            onInitialTaskUsed={() => setSelectedTaskId(null)}
          />
        )}
        {view === 'inbox' && <InboxView onOpenTask={openTask} />}
        {view === 'projects' &&
          (selectedProjectId ? (
            <ProjectDetailView
              projectId={selectedProjectId}
              onBack={() => setSelectedProjectId(null)}
              onOpenTask={openTask}
              onCreateTask={(goal) => createTaskFromChat(goal, null)}
            />
          ) : (
            <ProjectsView onOpenProject={setSelectedProjectId} />
          ))}
        {view === 'cost' && <CostView identity={auth.identity} />}
        {view === 'automations' && <AutomationsView onOpenTask={openTask} />}
        {view === 'deliverables' && <DeliverablesView onOpenTask={openTask} />}
        {view === 'connectors' && (
          <ConnectorsView mode="resource" isAdmin={auth.identity.is_admin} />
        )}
        {view === 'admin' && <AdminView identity={auth.identity} />}
      </div>
    </>
  )
}
