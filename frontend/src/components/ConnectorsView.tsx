import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  createConnector,
  deleteConnector,
  describeError,
  fetchConnector,
  listConnectors,
  revokeCredential,
  saveCredential,
  setConnectorEnabled,
  testConnector,
  updateConnector,
  type Connector,
  type ConnectorPayload,
  type TestResult,
} from '../api/connectors'

type Panel = 'none' | 'create' | 'edit' | 'detail'

const EMPTY_FORM: ConnectorPayload = {
  name: '',
  description: '',
  endpoint: '',
  auth_method: 'none',
  allowed_tools: [],
}

// The interface follows lesson 13: streamable_http with personal tokens.
// OAuth, Figma and Feishu adapters are deliberately not offered here.
const AUTH_OPTIONS = [
  { value: 'none', label: '无需令牌（none）' },
  { value: 'personal_token', label: '个人令牌（personal_token）' },
] as const

const STATUS_LABEL: Record<Connector['test_status'], string> = {
  disabled: '已停用',
  untested: '尚未测试',
  stale: '配置已变更，结果过期',
  available: '测试通过',
  authorization_required: '需要重新授权',
  unreachable: '无法连接',
  protocol_error: '协议错误',
}

function statusTone(status: Connector['test_status']): string {
  if (status === 'available') return 'cv-status--success'
  if (status === 'disabled' || status === 'untested') return 'cv-status--info'
  return 'cv-status--warning'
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

function parseTools(value: string): string[] {
  return value
    .split('\n')
    .map((item) => item.trim())
    .filter((item) => item.length > 0)
}

export function ConnectorsView() {
  const [connectors, setConnectors] = useState<Connector[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [panel, setPanel] = useState<Panel>('none')
  const [form, setForm] = useState<ConnectorPayload>(EMPTY_FORM)
  const [formTools, setFormTools] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  const [selected, setSelected] = useState<Connector | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<TestResult | null>(null)
  const [testing, setTesting] = useState(false)
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<Connector | null>(null)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setLoadError(null)
    try {
      setConnectors(await listConnectors(signal))
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      setLoadError(describeError(error))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  const refreshSelected = useCallback(async (id: string) => {
    setDetailLoading(true)
    setDetailError(null)
    try {
      const detail = await fetchConnector(id)
      setSelected(detail)
    } catch (error) {
      setDetailError(describeError(error))
    } finally {
      setDetailLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const openCreate = useCallback(() => {
    setPanel('create')
    setForm(EMPTY_FORM)
    setFormTools('')
    setEditingId(null)
    setFormError(null)
    setNotice(null)
    setSelected(null)
    setTestResult(null)
  }, [])

  const openEdit = useCallback((item: Connector) => {
    setPanel('edit')
    setForm({
      name: item.name,
      description: item.description,
      endpoint: item.endpoint,
      auth_method: item.auth_method,
      allowed_tools: item.allowed_tools,
    })
    setFormTools(item.allowed_tools.join('\n'))
    setEditingId(item.connector_id)
    setFormError(null)
    setNotice(null)
    setSelected(null)
    setTestResult(null)
  }, [])

  const openDetail = useCallback(
    async (item: Connector) => {
      setPanel('detail')
      setFormError(null)
      setNotice(null)
      setToken('')
      setTestResult(null)
      setSelected(item)
      await refreshSelected(item.connector_id)
    },
    [refreshSelected],
  )

  const closePanel = useCallback(() => {
    setPanel('none')
    setSelected(null)
    setTestResult(null)
    setFormError(null)
  }, [])

  const submit = useCallback(
    async (event: FormEvent) => {
      event.preventDefault()
      setSaving(true)
      setFormError(null)
      setNotice(null)
      const payload: ConnectorPayload = {
        ...form,
        name: form.name.trim(),
        description: form.description.trim(),
        endpoint: form.endpoint.trim(),
        allowed_tools: parseTools(formTools),
      }
      try {
        if (editingId) {
          const updated = await updateConnector(editingId, payload)
          setNotice('配置已保存；修改配置会使旧的测试结果失效。')
          setSelected(updated)
        } else {
          const created = await createConnector(payload)
          setNotice('连接已创建，默认停用。请先授权，再明确启用。')
          setSelected(created)
        }
        await load()
        setPanel('none')
      } catch (error) {
        setFormError(describeError(error))
      } finally {
        setSaving(false)
      }
    },
    [editingId, form, formTools, load],
  )

  const toggle = useCallback(
    async (item: Connector) => {
      setBusy(true)
      setNotice(null)
      try {
        const next = await setConnectorEnabled(item.connector_id, !item.enabled)
        setNotice(next.enabled ? '连接已启用，可以发起测试。' : '连接已停用，新的运行不再使用。')
        await load()
        if (selected?.connector_id === item.connector_id) setSelected(next)
      } catch (error) {
        setNotice(describeError(error))
      } finally {
        setBusy(false)
      }
    },
    [load, selected],
  )

  const authorize = useCallback(
    async (item: Connector) => {
      setBusy(true)
      setNotice(null)
      try {
        const result = await saveCredential(item.connector_id, token)
        setToken('')
        setNotice(`${result.message} · 凭据版本 ${result.credential_version}`)
        await load()
        await refreshSelected(item.connector_id)
      } catch (error) {
        setNotice(describeError(error))
      } finally {
        setBusy(false)
      }
    },
    [load, refreshSelected, token],
  )

  const revoke = useCallback(
    async (item: Connector) => {
      setBusy(true)
      setNotice(null)
      try {
        const result = await revokeCredential(item.connector_id)
        setNotice(result.message)
        await load()
        await refreshSelected(item.connector_id)
      } catch (error) {
        setNotice(describeError(error))
      } finally {
        setBusy(false)
      }
    },
    [load, refreshSelected],
  )

  const runTest = useCallback(
    async (item: Connector) => {
      setTesting(true)
      setNotice(null)
      setTestResult(null)
      try {
        const result = await testConnector(item.connector_id)
        setTestResult(result)
        setSelected(result)
        await load()
      } catch (error) {
        setNotice(describeError(error))
      } finally {
        setTesting(false)
      }
    },
    [load],
  )

  const confirmDelete = useCallback(async () => {
    if (!deleteTarget) return
    setBusy(true)
    try {
      await deleteConnector(deleteTarget.connector_id)
      setNotice('连接已软删除；历史任务与审计记录保留。')
      setDeleteTarget(null)
      closePanel()
      await load()
    } catch (error) {
      setNotice(describeError(error))
    } finally {
      setBusy(false)
    }
  }, [closePanel, deleteTarget, load])

  const discovered = testResult?.discovered_tools ?? selected?.discovered_tools ?? []
  const usable = selected?.usable_tools ?? []

  return (
    <section className="tasks" aria-label="外部连接">
      <header className="tasks__head">
        <div>
          <h1 className="tasks__title">外部连接</h1>
          <p className="tasks__sub">
            配置 Streamable HTTP MCP 服务、保存个人令牌、发现工具后交给获准任务。
            第三方 OAuth、飞书与 Figma 专用适配尚未实现。
          </p>
        </div>
        <div className="tasks__actions">
          <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
            刷新
          </button>
          <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openCreate}>
            新建连接
          </button>
        </div>
      </header>

      {loadError && <div className="cv-alert cv-alert--danger" role="alert">{loadError}</div>}
      {notice && <div className="cv-alert" role="status">{notice}</div>}
      {detailError && <div className="cv-alert cv-alert--danger" role="alert">{detailError}</div>}

      {loading ? (
        <p className="demo-muted">正在加载连接…</p>
      ) : connectors.length === 0 ? (
        <div className="admin__empty">
          <p>还没有外部连接。</p>
          <p className="demo-muted">新建连接后默认停用，需授权并明确启用才能进入运行。</p>
        </div>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>服务地址</th>
                <th>认证</th>
                <th>状态</th>
                <th>工具</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {connectors.map((item) => (
                <tr key={item.connector_id}>
                  <td>{item.name}</td>
                  <td className="cv-mono">{item.endpoint}</td>
                  <td>{item.auth_method === 'none' ? '无需令牌' : '个人令牌'}</td>
                  <td>
                    <span className={`cv-status ${statusTone(item.test_status)}`}>
                      <span className="cv-status__dot" />
                      {STATUS_LABEL[item.test_status]}
                    </span>
                  </td>
                  <td className="cv-mono">{item.available_tool_count}</td>
                  <td>
                    <div className="tasks__row-actions">
                      <button
                        className="cv-button cv-button--ghost cv-button--sm"
                        type="button"
                        onClick={() => void openDetail(item)}
                      >
                        详情
                      </button>
                      <button
                        className="cv-button cv-button--ghost cv-button--sm"
                        type="button"
                        disabled={busy}
                        onClick={() => void toggle(item)}
                      >
                        {item.enabled ? '停用' : '启用'}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {(panel === 'create' || panel === 'edit') && (
        <form className="panel-card connector-form" onSubmit={(event) => void submit(event)}>
          <h2>{editingId ? '编辑连接' : '新建连接'}</h2>
          <label className="cv-field">
            <span className="cv-field__label">名称</span>
            <input
              className="cv-input"
              value={form.name}
              maxLength={200}
              onChange={(event) => setForm({ ...form, name: event.target.value })}
              required
            />
          </label>
          <label className="cv-field">
            <span className="cv-field__label">描述</span>
            <input
              className="cv-input"
              value={form.description}
              maxLength={1000}
              onChange={(event) => setForm({ ...form, description: event.target.value })}
            />
          </label>
          <label className="cv-field">
            <span className="cv-field__label">服务地址（HTTPS；本地教学需显式放行）</span>
            <input
              className="cv-input cv-mono"
              value={form.endpoint}
              onChange={(event) => setForm({ ...form, endpoint: event.target.value })}
              placeholder="https://mcp.example.com/mcp"
              required
            />
          </label>
          <div className="cv-field">
            <span className="cv-field__label">认证方式</span>
            <div className="cv-segmented" role="group" aria-label="认证方式">
              {AUTH_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  className={`cv-segmented__item ${
                    form.auth_method === option.value ? 'cv-segmented__item--active' : ''
                  }`}
                  type="button"
                  aria-pressed={form.auth_method === option.value}
                  onClick={() =>
                    setForm({ ...form, auth_method: option.value })
                  }
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <label className="cv-field">
            <span className="cv-field__label">允许的工具（每行一个；留空则发现后无可执行工具）</span>
            <textarea
              className="cv-input"
              rows={4}
              value={formTools}
              onChange={(event) => setFormTools(event.target.value)}
              placeholder={'search_documents\nread_document'}
            />
          </label>
          {formError && <div className="cv-alert cv-alert--danger" role="alert">{formError}</div>}
          <div className="tasks__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={closePanel}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
              {saving ? '保存中…' : '保存'}
            </button>
          </div>
        </form>
      )}

      {panel === 'detail' && selected && (
        <div className="panel-card connector-detail">
          <div className="tasks__head">
            <div>
              <h2>{selected.name}</h2>
              <p className="demo-muted cv-mono">{selected.endpoint}</p>
            </div>
            <div className="tasks__actions">
              <button className="cv-button cv-button--ghost" type="button" onClick={closePanel}>
                关闭
              </button>
              <button
                className="cv-button cv-button--secondary"
                type="button"
                disabled={busy}
                onClick={() => openEdit(selected)}
              >
                编辑
              </button>
              <button
                className="cv-button cv-button--danger"
                type="button"
                onClick={() => setDeleteTarget(selected)}
              >
                删除
              </button>
            </div>
          </div>

          {detailLoading ? (
            <p className="demo-muted">正在加载详情…</p>
          ) : (
            <>
              <dl className="connector-meta">
                <div>
                  <dt>连接 ID</dt>
                  <dd className="cv-mono">{selected.connector_id}</dd>
                </div>
                <div>
                  <dt>配置版本</dt>
                  <dd className="cv-mono">{selected.config_revision}</dd>
                </div>
                <div>
                  <dt>授权状态</dt>
                  <dd>{selected.authorized ? '当前身份已配置令牌' : '当前身份未配置令牌'}</dd>
                </div>
                <div>
                  <dt>测试状态</dt>
                  <dd>
                    <span className={`cv-status ${statusTone(selected.test_status)}`}>
                      <span className="cv-status__dot" />
                      {STATUS_LABEL[selected.test_status]}
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>测试时间</dt>
                  <dd className="cv-mono">{timeOf(selected.test_checked_at)}</dd>
                </div>
              </dl>

              {testResult && (
                <div className="connector-test-result">
                  <h3>本次测试</h3>
                  <p className="demo-muted">
                    协议 {testResult.protocol_version ?? '未知'} · SDK {testResult.sdk_version ?? '未知'} · 服务{' '}
                    {testResult.server_name ?? '未知'} · 可用工具 {testResult.usable_tool_count}
                  </p>
                  {testResult.error_message && (
                    <div className="cv-alert cv-alert--danger" role="alert">
                      {testResult.error_message}
                    </div>
                  )}
                </div>
              )}

              <div className="connector-tools">
                <h3>工具</h3>
                {discovered.length === 0 ? (
                  <p className="demo-muted">尚无发现结果。启用连接并发起测试后显示真实工具摘要。</p>
                ) : (
                  <ul>
                    {discovered.map((tool) => {
                      const allowed = selected.allowed_tools.includes(tool.name)
                      return (
                        <li key={tool.name}>
                          <code className="cv-mono">{tool.name}</code>
                          {allowed ? ' · 已允许' : ' · 未允许'}
                          {tool.description && <span> — {tool.description}</span>}
                        </li>
                      )
                    })}
                  </ul>
                )}
                {usable.length > 0 && (
                  <p className="demo-muted">获准且已发现：{usable.map((item) => item.name).join('、')}</p>
                )}
              </div>

              <div className="connector-actions">
                {selected.auth_method === 'personal_token' && (
                  <>
                    <label className="cv-field">
                      <span className="cv-field__label">个人令牌（仅从此处提交，保存后不回显）</span>
                      <input
                        className="cv-input cv-mono"
                        type="password"
                        value={token}
                        onChange={(event) => setToken(event.target.value)}
                        placeholder="粘贴个人令牌"
                      />
                    </label>
                    <div className="tasks__actions">
                      <button
                        className="cv-button cv-button--primary"
                        type="button"
                        disabled={busy || !token.trim()}
                        onClick={() => void authorize(selected)}
                      >
                        保存令牌
                      </button>
                      <button
                        className="cv-button cv-button--secondary"
                        type="button"
                        disabled={busy || !selected.authorized}
                        onClick={() => void revoke(selected)}
                      >
                        本地撤销
                      </button>
                    </div>
                    <p className="demo-muted">
                      本地撤销只删除平台保存的凭据，不保证第三方令牌立即失效；已启动的运行可能仍持有凭据。
                    </p>
                  </>
                )}
                {selected.auth_method === 'none' && (
                  <p className="demo-muted">该连接无需令牌；远端是否可用以测试结果为准。</p>
                )}
                <div className="tasks__actions">
                  <button
                    className="cv-button cv-button--secondary"
                    type="button"
                    disabled={testing || !selected.enabled}
                    onClick={() => void runTest(selected)}
                  >
                    {testing ? '测试中…' : '连接测试'}
                  </button>
                  {!selected.enabled && (
                    <span className="demo-muted">连接已停用，请先启用再测试。</span>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {deleteTarget && (
        <div className="cv-dialog__overlay" role="presentation">
          <div className="cv-dialog" role="dialog" aria-modal="true" aria-label="确认删除连接">
            <h2>确认删除「{deleteTarget.name}」</h2>
            <p>删除为软删除：历史任务、对话与审计记录保留。停用和撤销不影响已经启动的运行。</p>
            <div className="tasks__actions">
              <button className="cv-button cv-button--secondary" type="button" onClick={() => setDeleteTarget(null)}>
                取消
              </button>
              <button className="cv-button cv-button--danger" type="button" disabled={busy} onClick={() => void confirmDelete()}>
                确认删除
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
