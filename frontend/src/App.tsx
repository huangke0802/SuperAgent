import { useState } from 'react'
import { ServiceStatus } from './components/ServiceStatus'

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

function WorkspaceView() {
  return (
    <>
      <section className="threads" aria-label="Agent 列表">
        <ul className="thread-list">
          <li className="thread">
            <span className="agent-avatar" aria-hidden="true">✦</span>
            <span className="thread__name">SuperAgent</span>
            <span className="demo-muted">未接入</span>
          </li>
        </ul>
        <button className="new-chat" type="button" disabled title="后续实现">
          ＋ 新建 Agent · 后续实现
        </button>
      </section>

      <main className="chat" aria-label="对话工作台">
        <div className="demo-chat-head">
          <span>SuperAgent</span>
          <span className="demo-muted">工作台 · 功能后续实现</span>
        </div>

        <ServiceStatus />

        <div className="messages">
          <div className="demo-welcome">
            <h1>你想完成什么工作？</h1>
            <p>
              本阶段只展示真实服务状态。任务提交、聊天、资料上传与 Agent
              执行将在后续课程接入。
            </p>
            <div className="demo-suggestions">
              <button className="btn" type="button" disabled>
                描述工作目标<small>后续实现</small>
              </button>
              <button className="btn" type="button" disabled>
                选择 Agent<small>后续实现</small>
              </button>
              <button className="btn" type="button" disabled>
                上传资料<small>后续实现</small>
              </button>
            </div>
          </div>
        </div>

        <form className="composer" onSubmit={(event) => event.preventDefault()}>
          <textarea
            className="composer__input"
            rows={2}
            disabled
            aria-label="工作目标，后续实现"
            placeholder="工作目标输入 · 后续实现"
          />
          <div className="composer__row">
            <button
              className="attach-btn"
              type="button"
              disabled
              aria-label="资料上传，后续实现"
            >
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                aria-hidden="true"
              >
                <path d="m21 11-9 9a6 6 0 0 1-8-8l9-9a4 4 0 0 1 6 6l-9 9a2 2 0 0 1-3-3l9-9" />
              </svg>
            </button>
            <span className="demo-muted">资料上传 · 后续实现</span>
            <div className="composer__actions">
              <select className="composer__model" disabled aria-label="Agent 选择，后续实现">
                <option>Agent 选择 · 后续实现</option>
              </select>
              <button
                className="send"
                type="submit"
                disabled
                aria-label="提交任务，后续实现"
                title="后续实现"
              >
                ↑
              </button>
            </div>
          </div>
        </form>
      </main>

      <aside className="panel" aria-label="Agent 工作信息">
        <section className="panel__block">
          <div className="agent-card">
            <div className="agent-card__who">
              <span className="agent-avatar agent-card__avatar" aria-hidden="true">
                ✦
              </span>
              <div className="agent-card__text">
                <h3 className="agent-card__name">SuperAgent</h3>
                <p className="agent-card__sub">理解目标，协调工作</p>
                <span className="demo-project">页面外壳 · 尚未接入 Agent</span>
              </div>
            </div>
          </div>
        </section>
        <section className="panel-card">
          <span className="panel-card__title">最近任务</span>
          <p className="demo-muted">任务将在后续课程接入，当前不展示示例数据。</p>
        </section>
        <section className="panel-card">
          <span className="panel-card__title">工作成果</span>
          <p className="demo-muted">交付物将在后续课程接入，当前不展示示例成果。</p>
        </section>
        <section className="panel-card">
          <span className="panel-card__title">工作方法</span>
          <p className="demo-muted">澄清目标 → 确认任务 → 查看交付</p>
          <p className="demo-muted">Skill 与工具管理尚未实现。</p>
        </section>
      </aside>
    </>
  )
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
        <span>第五课 · 服务基础链路，业务功能尚未接入</span>
        <span>服务状态来自真实 API，其余入口仅保留布局</span>
      </div>
      <div className={`layout ${view === 'admin' ? 'layout--admin' : ''}`}>
        {view === 'workspace' && <WorkspaceView />}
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
