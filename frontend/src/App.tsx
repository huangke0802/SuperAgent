import { useState } from 'react'
import { ChatWorkspace } from './components/ChatWorkspace'

type ViewKey = 'workspace' | 'tasks' | 'deliverables' | 'admin'

const NAV_ITEMS: { key: ViewKey; label: string }[] = [
  { key: 'workspace', label: '工作台' },
  { key: 'tasks', label: '任务' },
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

function EmptyView({ title, subtitle }: { title: string; subtitle: string }) {
  return (
    <section className="admin" aria-label={title}>
      <div className="admin__head">
        <h1 className="admin__title">{title}</h1>
        <p className="admin__sub">{subtitle}</p>
      </div>
      <div className="admin__body">
        <div className="admin__empty">
          <p>暂无数据</p>
          <p className="demo-muted">
            {title}将在后续课程接入，本阶段不展示伪造的任务或成果。
          </p>
        </div>
      </div>
    </section>
  )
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
        <span>第七课 · 对话已接入 Runtime，回复来自测试 CLI</span>
        <span>任务、工作成果与管理入口仅保留布局</span>
      </div>
      <div className={`layout ${view === 'admin' ? 'layout--admin' : ''}`}>
        {view === 'workspace' && <ChatWorkspace />}
        {view === 'tasks' && (
          <EmptyView title="任务" subtitle="执行进度与审阅结论将在后续课程接入" />
        )}
        {view === 'deliverables' && (
          <EmptyView title="工作成果" subtitle="交付物与关联任务将在后续课程接入" />
        )}
        {view === 'admin' && <AdminView />}
      </div>
    </>
  )
}
