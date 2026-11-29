import { useCallback, useState } from 'react'
import { AutomationsView } from './components/AutomationsView'
import { ChatWorkspace } from './components/ChatWorkspace'
import { DeliverablesView } from './components/DeliverablesView'
import { TasksView } from './components/TasksView'

type ViewKey = 'workspace' | 'tasks' | 'automations' | 'deliverables' | 'admin'

const NAV_ITEMS: { key: ViewKey; label: string }[] = [
  { key: 'workspace', label: '工作台' },
  { key: 'tasks', label: '任务' },
  { key: 'automations', label: '自动化' },
  { key: 'deliverables', label: '工作成果' },
  { key: 'admin', label: '管理' },
]

const ADMIN_SECTIONS = [
  { key: 'overview', label: '使用概览' },
  { key: 'users', label: '用户与额度' },
  { key: 'agents', label: 'Agent 管理' },
  { key: 'models', label: '模型配置' },
  { key: 'usage', label: '用量' },
] as const

type AdminKey = (typeof ADMIN_SECTIONS)[number]['key']

const ADMIN_PLACEHOLDERS: Record<AdminKey, string> = {
  overview: '概览数据尚未实现，不展示示例统计。',
  users: '用户与额度管理尚未实现；本阶段不提供登录与授权。',
  agents: 'Agent 配置尚未实现，不展示虚构的 Agent 账号。',
  models: '模型配置尚未实现，不展示示例密钥或模型状态。',
  usage: '用量统计尚未实现；未知用量不会按零展示。',
}

function AdminView() {
  const [section, setSection] = useState<AdminKey>('overview')
  const current = ADMIN_SECTIONS.find((item) => item.key === section) ?? ADMIN_SECTIONS[0]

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
          <p className="admin__sub">管理入口 · 尚未实现</p>
        </div>
        <div className="admin__body">
          {section === 'overview' ? (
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
  const [view, setView] = useState<ViewKey>('workspace')
  const [taskGoal, setTaskGoal] = useState<string | null>(null)
  const [taskSourceSessionId, setTaskSourceSessionId] = useState<string | null>(null)
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null)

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

  return (
    <>
      <header className="topbar">
        <div className="brand">
          <a
            className="brand__home"
            href="#workspace"
            aria-label="SuperAgent 工作台"
            onClick={(event) => {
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
              onClick={() => setView(item.key)}
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className="topbar__right">
          <span className="demo-muted">教学版 · 无需登录</span>
        </div>
      </header>
      <div className="demo-note">
        <span>第九课 · 自动化调度、补跑与重叠处理；对话与任务均使用测试 CLI</span>
        <span>管理入口仍保留布局</span>
      </div>
      <div className={`layout ${view === 'admin' ? 'layout--admin' : ''}`}>
        {view === 'workspace' && <ChatWorkspace onCreateTask={createTaskFromChat} />}
        {view === 'tasks' && (
          <TasksView
            prefill={taskGoal}
            sourceSessionId={taskSourceSessionId}
            onPrefillUsed={consumePrefill}
            initialTaskId={selectedTaskId}
            onInitialTaskUsed={() => setSelectedTaskId(null)}
          />
        )}
        {view === 'automations' && <AutomationsView onOpenTask={openTask} />}
        {view === 'deliverables' && <DeliverablesView onOpenTask={openTask} />}
        {view === 'admin' && <AdminView />}
      </div>
    </>
  )
}
