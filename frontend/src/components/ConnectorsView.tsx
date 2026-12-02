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
  type ToolSchema,
} from '../api/connectors'

type Panel = 'none' | 'create' | 'edit'
type Props = {
  mode?: 'resource' | 'admin'
  isAdmin?: boolean
}

const EMPTY_FORM: ConnectorPayload = {
  name: '',
  description: '',
  endpoint: '',
  auth_method: 'none',
  allowed_tools: [],
}

const AUTH_OPTIONS = [
  { value: 'none', label: '无需令牌' },
  { value: 'personal_token', label: '员工各自的 Token' },
  { value: 'shared_token', label: '公司统一 Token（需服务端配置）' },
] as const

const STATUS_LABEL: Record<string, string> = {
  disabled: '已停用',
  notSetUp: '未配置',
  noToken: 'Token 未设置',
  ready: '可用',
  connected: '已连接',
  error: '错误',
}

const TEST_LABEL: Record<Connector['test_status'], string> = {
  disabled: '已停用',
  untested: '尚未测试',
  stale: '配置已变更，结果过期',
  available: '测试通过',
  authorization_required: '需要重新授权',
  unreachable: '无法连接',
  protocol_error: '协议错误',
}

function statusTone(status: string): string {
  if (status === 'connected' || status === 'ready') return 'cv-status--success'
  if (status === 'disabled' || status === 'notSetUp' || status === 'untested') return 'cv-status--info'
  if (status === 'error') return 'cv-status--danger'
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
  return value.split('\n').map((item) => item.trim()).filter((item) => item.length > 0)
}

function canSeeTools(item: Connector): boolean {
  if (!item.enabled) return false
  if (item.system && !item.set_up) return false
  if (item.needs_authorization && !item.authorized) return false
  return true
}

function toolParams(tool: ToolSchema): { name: string; type?: string; required: boolean }[] {
  const schema = tool.input_schema as
    | { properties?: Record<string, { type?: string }>; required?: string[] }
    | undefined
  const required = Array.isArray(schema?.required) ? schema.required : []
  return Object.entries(schema?.properties ?? {}).map(([name, value]) => ({
    name,
    type: value?.type,
    required: required.includes(name),
  }))
}

export function ConnectorsView({ mode = 'resource', isAdmin = true }: Props) {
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
  const [account, setAccount] = useState('')
  const [busy, setBusy] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<Connector | null>(null)

  const [toolsFor, setToolsFor] = useState<Connector | null>(null)
  const [toolsLoading, setToolsLoading] = useState(false)
  const [toolsResult, setToolsResult] = useState<TestResult | null>(null)
  const [toolsError, setToolsError] = useState<string | null>(null)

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
      setSelected(await fetchConnector(id))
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
      auth_method: item.auth_method === 'shared_token' ? 'personal_token' : item.auth_method === 'oauth' ? 'none' : item.auth_method,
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
      setPanel('none')
      setFormError(null)
      setNotice(null)
      setToken('')
      setAccount(item.needs_account ? item.account ?? '' : '')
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
        const result = await saveCredential(item.connector_id, token, account)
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
    [account, load, refreshSelected, token],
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

  const openTools = useCallback(async (item: Connector) => {
    setToolsFor(item)
    setToolsLoading(true)
    setToolsError(null)
    setToolsResult(null)
    try {
      setToolsResult(await testConnector(item.connector_id))
    } catch (error) {
      setToolsError(describeError(error))
    } finally {
      setToolsLoading(false)
    }
  }, [])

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
    <section className="tasks" aria-label="连接">
      <header className="tasks__head">
        <div>
          <h1 className="tasks__title">{mode === 'resource' ? '连接' : '外部连接'}</h1>
          <p className="tasks__sub">
            公司与外部系统的连接。由管理员添加；需要以你本人身份使用的，由你自己授权。
          </p>
        </div>
        <div className="tasks__actions">
          <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
            刷新
          </button>
          {isAdmin && (
            <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openCreate}>
              + 添加连接
            </button>
          )}
        </div>
      </header>

      {loadError && <div className="cv-alert cv-alert--danger" role="alert">{loadError}</div>}
      {notice && <div className="cv-alert" role="status">{notice}</div>}
      {detailError && <div className="cv-alert cv-alert--danger" role="alert">{detailError}</div>}

      {loading ? (
        <p className="demo-muted">正在加载连接…</p>
      ) : connectors.length === 0 ? (
        <div className="admin__empty">
          <p>还没有连接。</p>
          <p className="demo-muted">管理员添加后，需要本人身份的连接由员工单独授权。</p>
        </div>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table connector-table">
            <thead>
              <tr>
                <th>连接</th>
                <th>用途</th>
                <th>状态</th>
                <th>我的授权</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {connectors.map((item) => (
                <tr key={item.connector_id}>
                  <td>
                    <div className="connector-name">
                      {item.name}
                      {item.system && <span className="connector-tag">内置</span>}
                    </div>
                    <div className="demo-muted">{item.description}</div>
                    {isAdmin && item.endpoint && <code className="cv-mono">{item.endpoint}</code>}
                  </td>
                  <td>{item.usage}</td>
                  <td>
                    <span className={`cv-status ${statusTone(item.status)}`}>
                      <span className="cv-status__dot" />
                      {STATUS_LABEL[item.status] ?? item.status}
                    </span>
                    {item.system && (
                      <div className="demo-muted cv-mono">已授权 {item.authorized_count}</div>
                    )}
                  </td>
                  <td>
                    {!item.needs_authorization ? (
                      <span className="demo-muted">无需授权</span>
                    ) : !item.set_up ? (
                      <span className="demo-muted">等管理员配置后才能授权</span>
                    ) : item.authorized ? (
                      <div className="connector-mine">
                        <span>{item.account ?? '已配置'}</span>
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          onClick={() => void openDetail(item)}
                        >
                          更换 Token
                        </button>
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          disabled={busy}
                          onClick={() => void revoke(item)}
                        >
                          撤销
                        </button>
                      </div>
                    ) : (
                      <button
                        className="cv-button cv-button--secondary cv-button--sm"
                        type="button"
                        onClick={() => void openDetail(item)}
                      >
                        填写 Token
                      </button>
                    )}
                  </td>
                  <td>
                    <div className="tasks__row-actions">
                      {canSeeTools(item) && (
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          onClick={() => void openTools(item)}
                        >
                          能力
                        </button>
                      )}
                      {item.system ? (
                        <button
                          className={`cv-switch ${item.enabled ? 'cv-switch--checked' : ''}`}
                          type="button"
                          role="switch"
                          aria-checked={item.enabled}
                          aria-label={`${item.enabled ? '停用' : '启用'}${item.name}`}
                          disabled={busy}
                          onClick={() => void toggle(item)}
                        >
                          <span className="cv-switch__thumb" />
                        </button>
                      ) : (
                        <>
                          <button
                            className="cv-button cv-button--ghost cv-button--sm"
                            type="button"
                            onClick={() => void openDetail(item)}
                          >
                            详情
                          </button>
                          {isAdmin && (
                            <>
                              <button
                                className="cv-button cv-button--ghost cv-button--sm"
                                type="button"
                                onClick={() => openEdit(item)}
                              >
                                编辑
                              </button>
                              <button
                                className="cv-button cv-button--ghost cv-button--sm"
                                type="button"
                                onClick={() => setDeleteTarget(item)}
                              >
                                删除
                              </button>
                            </>
                          )}
                        </>
                      )}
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
          <h2>{editingId ? '编辑连接' : '添加连接'}</h2>
          <label className="cv-field">
            <span className="cv-field__label">名称</span>
            <input className="cv-input" value={form.name} maxLength={200} onChange={(event) => setForm({ ...form, name: event.target.value })} required />
          </label>
          <label className="cv-field">
            <span className="cv-field__label">描述</span>
            <input className="cv-input" value={form.description} maxLength={1000} onChange={(event) => setForm({ ...form, description: event.target.value })} />
          </label>
          <label className="cv-field">
            <span className="cv-field__label">命令或 URL（本课仅支持 HTTPS MCP 服务）</span>
            <input className="cv-input cv-mono" value={form.endpoint} onChange={(event) => setForm({ ...form, endpoint: event.target.value })} placeholder="https://mcp.example.com/mcp" required />
          </label>
          <div className="cv-field">
            <span className="cv-field__label">授权方式</span>
            <div className="cv-segmented" role="group" aria-label="授权方式">
              {AUTH_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  className={`cv-segmented__item ${form.auth_method === option.value ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.auth_method === option.value}
                  onClick={() => setForm({ ...form, auth_method: option.value })}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
          <label className="cv-field">
            <span className="cv-field__label">允许的工具（每行一个）</span>
            <textarea className="cv-input" rows={4} value={formTools} onChange={(event) => setFormTools(event.target.value)} placeholder={'search_documents\nread_document'} />
          </label>
          {formError && <div className="cv-alert cv-alert--danger" role="alert">{formError}</div>}
          <div className="tasks__actions">
            <button className="cv-button cv-button--secondary" type="button" onClick={closePanel}>取消</button>
            <button className="cv-button cv-button--primary" type="submit" disabled={saving}>{saving ? '保存中…' : '保存'}</button>
          </div>
        </form>
      )}

      {panel === 'none' && selected && (
        <div className="panel-card connector-detail">
          <div className="tasks__head">
            <div>
              <h2>{selected.name}</h2>
              <p className="demo-muted cv-mono">{selected.endpoint || '未配置服务地址'}</p>
            </div>
            <div className="tasks__actions">
              <button className="cv-button cv-button--ghost" type="button" onClick={closePanel}>关闭</button>
              {!selected.system && isAdmin && (
                <button className="cv-button cv-button--secondary" type="button" onClick={() => openEdit(selected)}>编辑</button>
              )}
              {!selected.system && isAdmin && (
                <button className="cv-button cv-button--danger" type="button" onClick={() => setDeleteTarget(selected)}>删除</button>
              )}
            </div>
          </div>

          {detailLoading ? (
            <p className="demo-muted">正在加载详情…</p>
          ) : (
            <>
              <dl className="connector-meta">
                <div><dt>连接 ID</dt><dd className="cv-mono">{selected.connector_id}</dd></div>
                <div><dt>状态</dt><dd><span className={`cv-status ${statusTone(selected.status)}`}><span className="cv-status__dot" />{STATUS_LABEL[selected.status] ?? selected.status}</span></dd></div>
                <div><dt>个人授权</dt><dd>{selected.authorized ? selected.account ?? '已配置' : '未配置'}</dd></div>
                <div><dt>测试结果</dt><dd>{TEST_LABEL[selected.test_status]}</dd></div>
                <div><dt>测试时间</dt><dd className="cv-mono">{timeOf(selected.test_checked_at)}</dd></div>
                {selected.token_env && <div><dt>Token 环境变量</dt><dd className="cv-mono">{selected.token_env}</dd></div>}
              </dl>

              {selected.system && (
                <p className="demo-muted">
                  这是由「管理 → 连接配置」生成的系统连接，只能启用或停用，不能在此修改或删除。
                </p>
              )}
              {selected.auth_method === 'oauth' && (
                <p className="demo-muted">
                  本课未接入第三方 OAuth 跳转；可先使用个人令牌，配置指引在「管理 → 连接配置」。
                </p>
              )}

              {selected.needs_authorization && (
                <div className="connector-actions">
                  {selected.needs_account && (
                    <label className="cv-field">
                      <span className="cv-field__label">账号或站点地址</span>
                      <input className="cv-input" value={account} onChange={(event) => setAccount(event.target.value)} placeholder={selected.site ? '员工邮箱或用户名' : 'https://gitlab.example.com'} />
                    </label>
                  )}
                  <label className="cv-field">
                    <span className="cv-field__label">个人令牌（保存后不回显）</span>
                    <input className="cv-input cv-mono" type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="粘贴个人令牌" />
                  </label>
                  <div className="tasks__actions">
                    <button className="cv-button cv-button--primary" type="button" disabled={busy || !token.trim()} onClick={() => void authorize(selected)}>
                      保存令牌
                    </button>
                    <button className="cv-button cv-button--secondary" type="button" disabled={busy || !selected.authorized} onClick={() => void revoke(selected)}>
                      本地撤销
                    </button>
                  </div>
                  <p className="demo-muted">本地撤销只删除平台保存的凭据，不保证第三方令牌立即失效。</p>
                </div>
              )}

              {selected.auth_method === 'none' && (
                <p className="demo-muted">该连接无需个人令牌；远端是否可用以测试结果为准。</p>
              )}

              <div className="connector-actions">
                <div className="tasks__actions">
                  <button className="cv-button cv-button--secondary" type="button" disabled={testing || !selected.enabled} onClick={() => void runTest(selected)}>
                    {testing ? '测试中…' : '连接测试'}
                  </button>
                  {canSeeTools(selected) && (
                    <button className="cv-button cv-button--ghost" type="button" onClick={() => void openTools(selected)}>查看能力</button>
                  )}
                </div>
              </div>

              <div className="connector-tools">
                <h3>工具</h3>
                {discovered.length === 0 ? (
                  <p className="demo-muted">尚无发现结果。启用连接、完成授权并发起测试后显示真实工具摘要。</p>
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
                {usable.length > 0 && <p className="demo-muted">获准且已发现：{usable.map((item) => item.name).join('、')}</p>}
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
              <button className="cv-button cv-button--secondary" type="button" onClick={() => setDeleteTarget(null)}>取消</button>
              <button className="cv-button cv-button--danger" type="button" disabled={busy} onClick={() => void confirmDelete()}>确认删除</button>
            </div>
          </div>
        </div>
      )}

      {toolsFor && (
        <div className="cv-dialog__overlay" role="presentation">
          <div className="cv-dialog connector-tools-drawer" role="dialog" aria-modal="true" aria-label={`${toolsFor.name}能力`}>
            <div className="cv-dialog__header">
              <h2 className="cv-dialog__title">{toolsFor.name} · 能力</h2>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              {toolsLoading ? (
                <p className="demo-muted">正在读取工具清单…</p>
              ) : toolsError ? (
                <div className="cv-alert cv-alert--danger" role="alert">{toolsError}</div>
              ) : toolsResult && toolsResult.discovered_tools.length > 0 ? (
                <div className="connector-tools">
                  <p className="demo-muted">
                    发现 {toolsResult.discovered_tools.length} 个工具 · {timeOf(toolsResult.test_checked_at)}
                  </p>
                  {toolsResult.discovered_tools.map((tool) => {
                    const params = toolParams(tool)
                    return (
                      <div className="ct-tool" key={tool.name}>
                        <div className="ct-tool__head"><code className="cv-mono">{tool.name}</code></div>
                        {tool.description && <p className="ct-tool__desc">{tool.description}</p>}
                        {params.length > 0 && (
                          <details>
                            <summary>参数 {params.length}</summary>
                            <ul>
                              {params.map((param) => (
                                <li key={param.name}>
                                  <code className="cv-mono">{param.name}</code>
                                  {param.type && <> · {param.type}</>}
                                  {param.required && <span className="ct-required">必填</span>}
                                </li>
                              ))}
                            </ul>
                          </details>
                        )}
                      </div>
                    )
                  })}
                </div>
              ) : (
                <p className="demo-muted">没有发现可用工具。</p>
              )}
            </div>
            <div className="cv-dialog__footer">
              <button className="cv-button cv-button--secondary" type="button" onClick={() => { setToolsFor(null); setToolsResult(null) }}>关闭</button>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
