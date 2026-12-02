import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  describeError,
  listIntegrations,
  saveIntegration,
  type Integration,
  type IntegrationPayload,
} from '../api/integrations'

type Guide = { intro: string; steps: string[]; note?: string; url?: string }

const GUIDES: Record<string, Guide> = {
  github: {
    intro: '在 GitHub 上创建一次 OAuth 应用。之后员工在「连接」页用自己的 GitHub 账号授权。',
    steps: [
      '在组织或个人设置中打开开发者设置，新建 OAuth App（不是 GitHub App）。',
      '应用名随意，例如 SuperAgent；首页填本服务的访问地址。',
      '把下方回调地址原样粘贴到 Authorization callback URL。',
      '创建后复制 Client ID，并生成 Client Secret。',
      '回到这里填入两项，打开启用并保存。',
    ],
    note: '若通过域名或代理访问，请先在基本设置里填写公网访问地址，否则回调地址会不匹配。',
    url: 'https://github.com/settings/developers',
  },
  gitee: {
    intro: '在 Gitee 上创建一次第三方应用。之后员工在「连接」页用自己的账号授权。',
    steps: [
      '打开 Gitee 设置 → 第三方应用 → 创建应用。',
      '应用名随意，应用主页填本服务地址。',
      '把下方回调地址原样粘贴到回调地址。',
      '勾选 user_info、projects、pull_requests、issues 和 notes。',
      '创建后复制 Client ID 与 Client Secret，填回这里并启用。',
    ],
    note: 'Gitee 令牌有效期一天，平台会自动续期。',
    url: 'https://gitee.com/oauth/applications',
  },
  feishu: {
    intro: '公司一个飞书应用，把消息送到每位员工的 SuperAgent；文档由员工本人授权。',
    steps: [
      '选择版本（飞书或 Lark），在对应开放平台创建企业自建应用。',
      '添加机器人能力，开通接收私聊与群聊、发送消息、读取用户与按手机号获取用户 ID 的权限。',
      '事件订阅选择长连接，订阅 im.message.receive_v1。',
      '创建版本并发布，确保成员可见。',
      '复制 App ID 与 App Secret，填回这里并启用。',
      '文档能力可选：添加下方回调地址并开通文档权限后重新发布。',
    ],
    note: '员工按账号手机号自动关联；未匹配时会在「连接」页显示绑定码。',
    url: 'https://open.feishu.cn/app',
  },
  dingtalk: {
    intro: '公司一个钉钉应用，把消息交给每位员工的 SuperAgent，用 Stream 模式，不需要公网地址。',
    steps: [
      '在钉钉开发者后台创建企业内部应用，添加机器人，消息接收选 Stream 模式。',
      '开通按手机号查询用户与机器人单聊发消息权限。',
      '复制 Client ID（AppKey）与 Client Secret（AppSecret），填回这里并启用。',
      '发布应用给公司成员。',
    ],
    note: '钉钉只把发给机器人的单聊和 @机器人 的群消息交给机器人。',
    url: 'https://open-dev.dingtalk.com/',
  },
  notion: {
    intro: '公司创建一个 Notion 公开集成，员工授权后选择允许 Agent 使用哪些页面。',
    steps: [
      '打开 Notion 集成页面，新建 Public integration。',
      '把下方回调地址原样填到 Redirect URI。',
      '勾选读取、更新、插入内容以及读取用户信息的权限。',
      '复制 OAuth Client ID 与 Client Secret，填回这里并启用。',
    ],
    url: 'https://www.notion.so/my-integrations',
  },
  atlassian: {
    intro: '公司注册一个 Atlassian OAuth 应用，员工用本人账号授权 Jira Cloud。',
    steps: [
      '在 Atlassian 开发者控制台创建 OAuth 2.0 集成。',
      '把下方回调地址加入 Authorization 回调列表。',
      '复制 Client ID 与 Client Secret，填回这里并启用。',
    ],
    url: 'https://developer.atlassian.com/console/myapps/',
  },
  confluence: {
    intro: 'Confluence 不用建应用，只要填公司站点地址。员工随后用自己的令牌授权。',
    steps: [
      '填平时打开 Confluence 的地址，例如 https://wiki.example.com。',
      '启用并保存。员工在「连接 → Confluence」用自己的令牌授权。',
    ],
    note: '本服务必须能访问该地址，并需要可运行 MCP 服务的环境。',
  },
}

const EMPTY_FORM: IntegrationPayload = { enabled: false, values: {} }

function integrationState(row: Integration): { label: string; tone: string } {
  if (!row.enabled) return { label: '未启用', tone: 'cv-status--info' }
  if (!row.configured) return { label: '未配置', tone: 'cv-status--warning' }
  if (row.status === 'error') return { label: '错误', tone: 'cv-status--danger' }
  if (row.status === 'connected') return { label: '已连接', tone: 'cv-status--success' }
  if (row.status === 'connecting') return { label: '连接中…', tone: 'cv-status--processing' }
  return { label: '已启用', tone: 'cv-status--success' }
}

export function IntegrationsView() {
  const [rows, setRows] = useState<Integration[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [editing, setEditing] = useState<Integration | null>(null)
  const [form, setForm] = useState<IntegrationPayload>(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [guide, setGuide] = useState<Integration | null>(null)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setLoadError(null)
    try {
      setRows(await listIntegrations(signal))
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      setLoadError(describeError(error))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const openEdit = useCallback((row: Integration) => {
    const values: Record<string, string> = {}
    row.fields.forEach((field) => {
      values[field.key] = field.secret ? '' : field.value ?? ''
    })
    setEditing(row)
    setForm({ enabled: row.enabled, values })
    setFormError(null)
    setNotice(null)
  }, [])

  const submit = useCallback(
    async (event: FormEvent) => {
      event.preventDefault()
      if (!editing) return
      setSaving(true)
      setFormError(null)
      setNotice(null)
      try {
        const saved = await saveIntegration(editing.key, form)
        setNotice(`${saved.name} 已保存。`)
        setEditing(null)
        await load()
      } catch (error) {
        setFormError(describeError(error))
      } finally {
        setSaving(false)
      }
    },
    [editing, form, load],
  )

  const copyCallback = useCallback(async (url: string) => {
    try {
      await navigator.clipboard.writeText(url)
      setNotice('回调地址已复制。')
    } catch {
      setNotice(url)
    }
  }, [])

  return (
    <section className="tasks" aria-label="连接配置">
      <header className="tasks__head">
        <div>
          <h1 className="tasks__title">连接配置</h1>
          <p className="tasks__sub">
            公司在外部系统上的应用。在这里配置一次，员工再到「连接」页面用自己的账号授权。
          </p>
        </div>
        <div className="tasks__actions">
          <button
            className="cv-button cv-button--secondary cv-button--sm"
            type="button"
            onClick={() => void load()}
          >
            刷新
          </button>
        </div>
      </header>

      {loadError && <div className="cv-alert cv-alert--danger" role="alert">{loadError}</div>}
      {notice && <div className="cv-alert" role="status">{notice}</div>}

      {loading ? (
        <p className="demo-muted">正在加载连接配置…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin integrations-table">
          <table className="cv-table">
            <thead>
              <tr>
                <th>系统</th>
                <th>状态</th>
                <th>配置</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const state = integrationState(row)
                const currentGuide = GUIDES[row.key]
                return (
                  <tr key={row.key}>
                    <td>
                      <div className="integration-name">{row.name}</div>
                      <div className="demo-muted">{row.description}</div>
                    </td>
                    <td>
                      <span className={`cv-status ${state.tone}`}>
                        <span className="cv-status__dot" />
                        {state.label}
                      </span>
                      {row.last_error && <div className="demo-muted">{row.last_error}</div>}
                    </td>
                    <td>
                      <div className="integration-fields">
                        {row.fields.map((field) => {
                          const option = field.options.find((item) => item.value === field.value)
                          const value = field.secret
                            ? field.set
                              ? '已保存 ••••'
                              : '未填写'
                            : option?.label ?? field.value ?? '未填写'
                          return (
                            <div key={field.key}>
                              <span>{field.label}：</span>
                              <span className={field.set ? '' : 'integration-missing'}>{value}</span>
                            </div>
                          )
                        })}
                      </div>
                    </td>
                    <td>
                      <div className="tasks__row-actions">
                        {currentGuide && (
                          <button
                            className="cv-button cv-button--ghost cv-button--sm"
                            type="button"
                            onClick={() => setGuide(row)}
                          >
                            配置指引
                          </button>
                        )}
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          onClick={() => openEdit(row)}
                        >
                          编辑
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      {editing && (
        <form className="cv-dialog__overlay" onSubmit={(event) => void submit(event)}>
          <div className="cv-dialog" role="dialog" aria-modal="true" aria-label={`编辑${editing.name}`}>
            <div className="cv-dialog__header">
              <h2 className="cv-dialog__title">{editing.name}</h2>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              <div className="integration-switch-row">
                <button
                  className={`cv-switch ${form.enabled ? 'cv-switch--checked' : ''}`}
                  type="button"
                  role="switch"
                  aria-checked={form.enabled}
                  aria-label="启用"
                  onClick={() => setForm({ ...form, enabled: !form.enabled })}
                >
                  <span className="cv-switch__thumb" />
                </button>
                <span>启用（员工随后才能授权）</span>
              </div>

              {editing.fields.map((field) => {
                const value = form.values[field.key] ?? ''
                if (field.options.length > 0 && field.options.length <= 4) {
                  return (
                    <div className="cv-field" key={field.key}>
                      <span className="cv-field__label">{field.label}</span>
                      <div className="cv-segmented" role="group" aria-label={field.label}>
                        {field.options.map((option) => (
                          <button
                            key={option.value}
                            className={`cv-segmented__item ${
                              value === option.value ? 'cv-segmented__item--active' : ''
                            }`}
                            type="button"
                            aria-pressed={value === option.value}
                            onClick={() =>
                              setForm({
                                ...form,
                                values: { ...form.values, [field.key]: option.value },
                              })
                            }
                          >
                            {option.label}
                          </button>
                        ))}
                      </div>
                    </div>
                  )
                }
                return (
                  <label className="cv-field" key={field.key}>
                    <span className="cv-field__label">{field.label}</span>
                    <input
                      className={`cv-input ${field.secret ? 'cv-mono' : ''}`}
                      type={field.secret ? 'password' : 'text'}
                      value={value}
                      placeholder={
                        field.secret && field.set ? '已保存，留空保持原值' : ''
                      }
                      onChange={(event) =>
                        setForm({
                          ...form,
                          values: { ...form.values, [field.key]: event.target.value },
                        })
                      }
                    />
                  </label>
                )
              })}

              {editing.callback_url && (
                <div className="integration-callback">
                  <span className="cv-field__label">回调地址（原样复制到对方平台）</span>
                  <code className="cv-mono">{editing.callback_url}</code>
                  <button
                    className="cv-button cv-button--ghost cv-button--sm"
                    type="button"
                    onClick={() => void copyCallback(editing.callback_url ?? '')}
                  >
                    复制
                  </button>
                </div>
              )}
              {formError && <div className="cv-alert cv-alert--danger" role="alert">{formError}</div>}
            </div>
            <div className="cv-dialog__footer">
              <button
                className="cv-button cv-button--secondary"
                type="button"
                onClick={() => setEditing(null)}
              >
                取消
              </button>
              <button className="cv-button cv-button--primary" type="submit" disabled={saving}>
                {saving ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        </form>
      )}

      {guide && GUIDES[guide.key] && (
        <div className="cv-dialog__overlay" role="presentation">
          <div className="cv-dialog" role="dialog" aria-modal="true" aria-label={`${guide.name}配置指引`}>
            <div className="cv-dialog__header">
              <h2 className="cv-dialog__title">{guide.name}配置指引</h2>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              <p>{GUIDES[guide.key].intro}</p>
              <ol className="integration-steps">
                {GUIDES[guide.key].steps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ol>
              {guide.callback_url && (
                <div className="integration-callback">
                  <code className="cv-mono">{guide.callback_url}</code>
                  <button
                    className="cv-button cv-button--ghost cv-button--sm"
                    type="button"
                    onClick={() => void copyCallback(guide.callback_url ?? '')}
                  >
                    复制
                  </button>
                </div>
              )}
              {GUIDES[guide.key].note && <p className="demo-muted">{GUIDES[guide.key].note}</p>}
              {GUIDES[guide.key].url && (
                <a
                  className="cv-button cv-button--secondary cv-button--sm"
                  href={GUIDES[guide.key].url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  打开对方控制台
                </a>
              )}
            </div>
            <div className="cv-dialog__footer">
              <button
                className="cv-button cv-button--secondary"
                type="button"
                onClick={() => setGuide(null)}
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
