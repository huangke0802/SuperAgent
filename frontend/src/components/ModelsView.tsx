import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import {
  ChatApiError,
  checkCliEngine,
  createBinding,
  createProvider,
  deleteBinding,
  deleteProvider,
  listBindings,
  listCliEngines,
  listProviderModels,
  listProviders,
  refreshProvider,
  updateBinding,
  updateProvider,
  type Binding,
  type CliEngine,
  type CreateProviderPayload,
  type Model,
  type Provider,
  type UpdateProviderPayload,
} from '../api/models'

type Tone = 'success' | 'warning' | 'danger' | 'info'
type Panel = 'none' | 'create' | 'edit'
type ProviderForm = {
  name: string
  kind: string
  vendor: string
  protocol: string
  base_url: string
  models_url: string
  api_key: string
  model_source: string
}
type BindingForm = {
  cli_key: string
  provider_id: string
  priority: string
  enabled: boolean
  default_model_id: string
}
type DeleteTarget =
  | { kind: 'provider'; provider: Provider }
  | { kind: 'binding'; binding: Binding }
type Option = { value: string; label: string; description?: string }

const TIANYI_DEFAULTS: ProviderForm = {
  name: '天翼 Token Plan',
  kind: 'relay',
  vendor: 'tianyi',
  protocol: 'anthropic',
  base_url: 'https://ai.ctaigw.cn/coding',
  models_url: '',
  api_key: '',
  model_source: 'static',
}
const EMPTY_PROVIDER_FORM: ProviderForm = {
  name: '',
  kind: 'official',
  vendor: '',
  protocol: 'openai',
  base_url: '',
  models_url: '',
  api_key: '',
  model_source: 'auto',
}
const EMPTY_BINDING_FORM: BindingForm = {
  cli_key: '',
  provider_id: '',
  priority: '1',
  enabled: true,
  default_model_id: '',
}

const DANGER_STATUSES = new Set([
  'error', 'failed', 'failure', 'invalid', 'unhealthy', 'unavailable',
  'danger', 'expired', '异常', '失效',
])
const WARNING_STATUSES = new Set([
  'warning', 'degraded', 'unchecked', 'unknown', 'pending', 'missing',
  'not_configured', 'disabled', '待检查', '停用', '未配置',
])
const SUCCESS_STATUSES = new Set([
  'success', 'ok', 'healthy', 'normal', 'active', 'ready',
  'configured', 'installed', '正常', '可用', '启用', '已安装',
])
const STATUS_LABELS: Record<string, string> = {
  error: '异常', failed: '异常', failure: '异常', invalid: '异常', unhealthy: '异常',
  danger: '异常', expired: '已失效', warning: '待检查', degraded: '待检查',
  unchecked: '待检查', unknown: '待检查', pending: '待检查', missing: '未配置',
  not_configured: '未配置', success: '正常', ok: '正常', healthy: '正常',
  normal: '正常', active: '正常', ready: '正常', configured: '正常',
  installed: '已安装',
  not_installed: '未安装',
  checked: '正常',
}

function errorMessage(error: unknown): string {
  if (error instanceof ChatApiError) return error.message
  if (error instanceof Error) return error.message
  return ''
}

function display(value: string | null | undefined): string {
  return value ? value : '—'
}

function timeOf(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  })
}

function contextOf(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN')
}

function priorityOf(value: string): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 1
}

function statusTone(status: string, lastError?: string | null): Tone {
  const normalized = status.trim().toLowerCase()
  if (DANGER_STATUSES.has(normalized) || lastError) return 'danger'
  if (WARNING_STATUSES.has(normalized)) return 'warning'
  if (SUCCESS_STATUSES.has(normalized)) return 'success'
  return 'warning'
}

function statusLabel(status: string, lastError?: string | null): string {
  if (lastError) return '异常'
  const normalized = status.trim().toLowerCase()
  const known = STATUS_LABELS[normalized]
  if (known) return known
  return status || '待检查'
}

function kindLabel(kind: string): string {
  return kind === 'relay' ? '转接' : '官方'
}

function modelRef(model: Model): string {
  return model.call_id || model.call_name
}

function modelLabel(model: Model): string {
  return model.display_name || model.call_name || model.call_id
}

function capabilityText(model: Model): string {
  return model.capabilities.length ? model.capabilities.join('、') : '—'
}

function StatusPill({ label, tone }: { label: string; tone: Tone }) {
  return (
    <span className={`cv-status cv-status--${tone}`} role="status">
      <span className="cv-status__dot" aria-hidden="true" />
      <span className="cv-status__label">{label}</span>
    </span>
  )
}

function ErrorAlert({ message }: { message: string | null }) {
  if (!message) return null
  return (
    <div className="cv-alert cv-alert--danger cv-alert--multiline models__alert" role="alert">
      {message}
    </div>
  )
}

function OptionSelect({
  options,
  value,
  label,
  placeholder,
  onChange,
  disabled = false,
}: {
  options: Option[]
  value: string
  label: string
  placeholder: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  const [open, setOpen] = useState(false)
  const selected = options.find((option) => option.value === value)

  return (
    <div
      className="models__select"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOpen(false)
      }}
    >
      <button
        className={`cv-select ${open ? 'cv-select--open' : ''}`}
        type="button"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((previous) => !previous)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') setOpen(false)
        }}
      >
        <span className={`cv-select__value ${selected ? '' : 'cv-select__value--placeholder'}`}>
          {selected?.label ?? placeholder}
        </span>
        <span className="cv-select__chevron" aria-hidden="true">▾</span>
      </button>
      {open && (
        <div className="cv-menu cv-scrollbar-thin" role="listbox" aria-label={label}>
          {options.length === 0 ? (
            <span className="models__select-empty">暂无选项</span>
          ) : (
            options.map((option) => (
              <button
                className={`cv-menu-item ${option.value === value ? 'cv-menu-item--selected' : ''}`}
                key={option.value}
                type="button"
                role="option"
                aria-selected={option.value === value}
                onClick={() => {
                  onChange(option.value)
                  setOpen(false)
                }}
              >
                <span>{option.label}</span>
                {option.description && <span className="models__option-note">{option.description}</span>}
              </button>
            ))
          )}
        </div>
      )}
    </div>
  )
}

function Segmented({
  options,
  value,
  label,
  onChange,
  disabled = false,
}: {
  options: Option[]
  value: string
  label: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  return (
    <div className="cv-segmented models__segmented" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          className={`cv-segmented__item ${option.value === value ? 'cv-segmented__item--active' : ''}`}
          key={option.value}
          type="button"
          aria-pressed={option.value === value}
          disabled={disabled}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

function TextField({
  label,
  value,
  onChange,
  placeholder,
  type = 'text',
  mono = false,
  required = false,
  disabled = false,
  autoComplete,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  type?: 'text' | 'password' | 'number'
  mono?: boolean
  required?: boolean
  disabled?: boolean
  autoComplete?: string
}) {
  return (
    <label className="cv-field">
      <span className="cv-field__label">{label}</span>
      <input
        className={`cv-input ${mono ? 'cv-mono' : ''}`.trim()}
        type={type}
        value={value}
        placeholder={placeholder}
        required={required}
        disabled={disabled}
        autoComplete={autoComplete}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  )
}

function FieldGroup({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="models__field-group">
      <span className="cv-field__label">{label}</span>
      {children}
    </div>
  )
}

export function ModelsView() {
  const [engines, setEngines] = useState<CliEngine[]>([])
  const [providers, setProviders] = useState<Provider[]>([])
  const [bindings, setBindings] = useState<Binding[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [sectionError, setSectionError] = useState<string | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const [providerPanel, setProviderPanel] = useState<Panel>('none')
  const [editingProviderId, setEditingProviderId] = useState<string | null>(null)
  const [providerForm, setProviderForm] = useState<ProviderForm>(EMPTY_PROVIDER_FORM)
  const [providerError, setProviderError] = useState<string | null>(null)
  const [detailProviderId, setDetailProviderId] = useState<string | null>(null)
  const [detailModels, setDetailModels] = useState<Model[]>([])
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)

  const [bindingPanel, setBindingPanel] = useState<Panel>('none')
  const [editingBindingId, setEditingBindingId] = useState<string | null>(null)
  const [bindingForm, setBindingForm] = useState<BindingForm>(EMPTY_BINDING_FORM)
  const [formModels, setFormModels] = useState<Model[]>([])
  const [formModelsLoading, setFormModelsLoading] = useState(false)
  const [bindingError, setBindingError] = useState<string | null>(null)

  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const detailRequest = useRef(0)
  const modelRequest = useRef(0)

  useEffect(() => {
    let active = true
    const controller = new AbortController()
    Promise.all([
      listCliEngines(controller.signal),
      listProviders(controller.signal),
      listBindings(controller.signal),
    ])
      .then(([engineList, providerList, bindingList]) => {
        if (!active) return
        setEngines(engineList)
        setProviders(providerList)
        setBindings(bindingList)
      })
      .catch((error: unknown) => {
        if (!active || (error instanceof DOMException && error.name === 'AbortError')) return
        setLoadError(errorMessage(error))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [])

  const detailProvider = providers.find((provider) => provider.id === detailProviderId) ?? null
  const cliOptions: Option[] = engines.map((engine) => ({
    value: engine.key,
    label: engine.label || engine.program || engine.key,
    description: engine.installed ? '已安装' : '未安装',
  }))
  const providerOptions: Option[] = providers.map((provider) => ({
    value: provider.id,
    label: provider.name,
    description: kindLabel(provider.kind),
  }))
  const formModelOptions: Option[] = formModels.map((model) => ({
    value: modelRef(model),
    label: `${modelLabel(model)} · ${modelRef(model)}`,
    description: model.available ? '可用' : '不可用',
  }))

  const upsertProvider = (provider: Provider) => {
    setProviders((previous) => {
      const index = previous.findIndex((item) => item.id === provider.id)
      if (index < 0) return [...previous, provider]
      const next = [...previous]
      next[index] = provider
      return next
    })
  }

  const upsertBinding = (binding: Binding) => {
    setBindings((previous) => {
      const index = previous.findIndex((item) => item.id === binding.id)
      if (index < 0) return [...previous, binding]
      const next = [...previous]
      next[index] = binding
      return next
    })
  }

  const loadFormModels = (providerId: string, fallback: Model[] = []) => {
    const requestId = ++modelRequest.current
    setFormModels(fallback)
    setFormModelsLoading(true)
    void listProviderModels(providerId)
      .then((models) => {
        if (modelRequest.current === requestId) setFormModels(models)
      })
      .catch((error: unknown) => {
        if (modelRequest.current === requestId) setBindingError(errorMessage(error))
      })
      .finally(() => {
        if (modelRequest.current === requestId) setFormModelsLoading(false)
      })
  }

  const handleCheckEngine = async (engine: CliEngine) => {
    setSectionError(null)
    setBusyKey(`engine:${engine.key}`)
    try {
      const checked = await checkCliEngine(engine.key)
      setEngines((previous) => previous.map((item) => (item.key === checked.key ? checked : item)))
    } catch (error) {
      setSectionError(errorMessage(error))
    } finally {
      setBusyKey(null)
    }
  }

  const openProviderCreate = () => {
    setSectionError(null)
    setProviderError(null)
    setProviderForm(EMPTY_PROVIDER_FORM)
    setEditingProviderId(null)
    setProviderPanel('create')
    setBindingPanel('none')
    setDetailProviderId(null)
  }

  const applyTianyiPreset = () => {
    setProviderForm((previous) => ({ ...TIANYI_DEFAULTS, api_key: previous.api_key }))
    setProviderError(null)
  }

  const updateProviderForm = (field: keyof ProviderForm, value: string) => {
    setProviderForm((previous) => ({ ...previous, [field]: value }))
  }

  const handleCreateProvider = async () => {
    setProviderError(null)
    const payload: CreateProviderPayload = {
      name: providerForm.name,
      kind: providerForm.kind,
      vendor: providerForm.vendor,
      protocol: providerForm.protocol,
      base_url: providerForm.base_url,
      models_url: providerForm.models_url || null,
      api_key: providerForm.api_key,
      model_source: providerForm.model_source,
    }
    try {
      const result = await createProvider(payload)
      upsertProvider(result.provider)
      setDetailModels(result.models)
      setDetailProviderId(result.provider.id)
      setDetailError(null)
      setProviderPanel('none')
    } catch (error) {
      setProviderError(errorMessage(error))
    }
  }

  const openProviderEdit = (provider: Provider) => {
    setSectionError(null)
    setProviderError(null)
    setEditingProviderId(provider.id)
    setProviderForm({
      name: provider.name,
      kind: provider.kind,
      vendor: provider.vendor,
      protocol: provider.protocol,
      base_url: provider.base_url,
      models_url: provider.models_url ?? '',
      api_key: '',
      model_source: provider.model_source,
    })
    setProviderPanel('edit')
    setBindingPanel('none')
  }

  const handleSaveProvider = async (provider: Provider) => {
    setProviderError(null)
    const payload: UpdateProviderPayload = {
      name: providerForm.name,
      protocol: providerForm.protocol,
      base_url: providerForm.base_url,
      models_url: providerForm.models_url || null,
      model_source: providerForm.model_source,
    }
    if (providerForm.api_key) payload.api_key = providerForm.api_key
    try {
      const result = await updateProvider(provider.id, payload)
      upsertProvider(result.provider)
      if (detailProviderId === provider.id) setDetailModels(result.models)
      setEditingProviderId(null)
      setProviderPanel('none')
    } catch (error) {
      setProviderError(errorMessage(error))
    }
  }

  const openProviderModels = (provider: Provider) => {
    const requestId = ++detailRequest.current
    setProviderPanel('none')
    setEditingProviderId(null)
    setBindingPanel('none')
    setDetailProviderId(provider.id)
    setDetailModels([])
    setDetailError(null)
    setDetailLoading(true)
    void listProviderModels(provider.id)
      .then((models) => {
        if (detailRequest.current === requestId) setDetailModels(models)
      })
      .catch((error: unknown) => {
        if (detailRequest.current === requestId) setDetailError(errorMessage(error))
      })
      .finally(() => {
        if (detailRequest.current === requestId) setDetailLoading(false)
      })
  }

  const closeProviderModels = () => {
    detailRequest.current += 1
    setDetailProviderId(null)
    setDetailModels([])
    setDetailError(null)
    setDetailLoading(false)
  }

  const handleRefreshProvider = async (provider: Provider) => {
    setSectionError(null)
    setBusyKey(`provider:${provider.id}`)
    try {
      const result = await refreshProvider(provider.id)
      upsertProvider(result.provider)
      if (detailProviderId === provider.id) setDetailModels(result.models)
    } catch (error) {
      setSectionError(errorMessage(error))
    } finally {
      setBusyKey(null)
    }
  }

  const openBindingCreate = () => {
    setSectionError(null)
    setBindingError(null)
    const form: BindingForm = {
      ...EMPTY_BINDING_FORM,
      cli_key: engines[0]?.key ?? '',
      provider_id: providers[0]?.id ?? '',
    }
    setBindingForm(form)
    setEditingBindingId(null)
    setBindingPanel('create')
    setProviderPanel('none')
    setDetailProviderId(null)
    if (form.provider_id) loadFormModels(form.provider_id)
    else setFormModels([])
  }

  const openBindingEdit = (binding: Binding) => {
    setSectionError(null)
    setBindingError(null)
    setEditingBindingId(binding.id)
    setBindingForm({
      cli_key: binding.cli_key,
      provider_id: binding.provider_id,
      priority: String(binding.priority),
      enabled: binding.enabled,
      default_model_id: binding.default_model_id ?? '',
    })
    setBindingPanel('edit')
    setProviderPanel('none')
    loadFormModels(binding.provider_id, binding.models)
  }

  const handleCreateBinding = async () => {
    setBindingError(null)
    try {
      const created = await createBinding({
        cli_key: bindingForm.cli_key,
        provider_id: bindingForm.provider_id,
        priority: priorityOf(bindingForm.priority),
        enabled: bindingForm.enabled,
      })
      const binding = bindingForm.default_model_id
        ? await updateBinding(created.id, { default_model_id: bindingForm.default_model_id })
        : created
      upsertBinding(binding)
      setBindingPanel('none')
    } catch (error) {
      setBindingError(errorMessage(error))
    }
  }

  const handleSaveBinding = async (binding: Binding) => {
    setBindingError(null)
    try {
      const updated = await updateBinding(binding.id, {
        priority: priorityOf(bindingForm.priority),
        enabled: bindingForm.enabled,
        default_model_id: bindingForm.default_model_id || null,
      })
      upsertBinding(updated)
      setBindingPanel('none')
      setEditingBindingId(null)
    } catch (error) {
      setBindingError(errorMessage(error))
    }
  }

  const handleToggleBinding = async (binding: Binding) => {
    setSectionError(null)
    setBusyKey(`binding:${binding.id}`)
    try {
      upsertBinding(await updateBinding(binding.id, { enabled: !binding.enabled }))
    } catch (error) {
      setSectionError(errorMessage(error))
    } finally {
      setBusyKey(null)
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return
    setDeleteError(null)
    setDeleting(true)
    try {
      if (deleteTarget.kind === 'provider') {
        const provider = deleteTarget.provider
        await deleteProvider(provider.id)
        setProviders((previous) => previous.filter((item) => item.id !== provider.id))
        setBindings((previous) => previous.filter((item) => item.provider_id !== provider.id))
        if (detailProviderId === provider.id) closeProviderModels()
      } else {
        const binding = deleteTarget.binding
        await deleteBinding(binding.id)
        setBindings((previous) => previous.filter((item) => item.id !== binding.id))
      }
      setDeleteTarget(null)
    } catch (error) {
      setDeleteError(errorMessage(error))
    } finally {
      setDeleting(false)
    }
  }

  const providerTemplate =
    providerForm.vendor === 'tianyi' && providerForm.model_source === 'static' ? 'tianyi' : 'custom'

  return (
    <div className="models">
      <div className="models__head">
        <h2 className="models__title">模型服务与 CLI 绑定</h2>
        <p className="models__sub">分别管理本机 CLI 引擎、模型服务地址，以及每个 CLI 使用哪个服务。</p>
      </div>
      <ErrorAlert message={loadError} />
      <ErrorAlert message={sectionError} />

      <section className="models__section cv-card cv-card--panel">
        <div className="models__section-head">
          <h3 className="models__section-title">CLI 引擎</h3>
          <span className="cv-field__helper">
            共 <span className="cv-mono">{engines.length}</span> 项 · 安装命令仅供参考，请在本机执行
          </span>
        </div>
        <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table">
            <thead>
              <tr>
                <th scope="col">CLI</th>
                <th scope="col">程序</th>
                <th scope="col">安装命令</th>
                <th scope="col">状态</th>
                <th scope="col">版本</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              {engines.length === 0 ? (
                <tr>
                  <td colSpan={6}>
                    <div className="models__empty">{loading ? '正在读取 CLI 引擎…' : '暂无 CLI 引擎。'}</div>
                  </td>
                </tr>
              ) : (
                engines.map((engine) => (
                  <tr key={engine.key}>
                    <td>
                      <span className="cv-mono">{engine.label || engine.key}</span>
                    </td>
                    <td>
                      <span className="cv-mono">{engine.program}</span>
                    </td>
                    <td>
                      <code className="cv-mono">{display(engine.install_command)}</code>
                    </td>
                    <td>
                      <StatusPill
                        label={statusLabel(engine.status)}
                        tone={statusTone(engine.status)}
                      />
                    </td>
                    <td>
                      <span className="cv-mono">{display(engine.version)}</span>
                    </td>
                    <td>
                      <div className="cv-table__actions">
                        <button
                          className="cv-button cv-button--ghost cv-button--sm"
                          type="button"
                          disabled={busyKey === `engine:${engine.key}`}
                          onClick={() => void handleCheckEngine(engine)}
                        >
                          检查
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

      <section className="models__section cv-card cv-card--panel">
        <div className="models__section-head">
          <h3 className="models__section-title">模型服务</h3>
          {providerPanel === 'none' && !detailProvider && (
            <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openProviderCreate}>
              新建服务
            </button>
          )}
          <span className="cv-field__helper">
            共 <span className="cv-mono">{providers.length}</span> 项
          </span>
        </div>

        {providerPanel === 'create' && (
          <form
            className="models__form"
            onSubmit={(event) => {
              event.preventDefault()
              void handleCreateProvider()
            }}
          >
            <div className="models__section-head">
              <h4 className="models__section-title">新建模型服务</h4>
              <span className="cv-field__helper">保存后会拉取或生成模型列表。</span>
            </div>
            <FieldGroup label="配置模板">
              <Segmented
                label="配置模板"
                value={providerTemplate}
                options={[
                  { value: 'custom', label: '自定义' },
                  { value: 'tianyi', label: '天翼 Token Plan' },
                ]}
                onChange={(value) => {
                  if (value === 'tianyi') applyTianyiPreset()
                  else {
                    setProviderForm((previous) => ({ ...EMPTY_PROVIDER_FORM, name: previous.name }))
                    setProviderError(null)
                  }
                }}
              />
            </FieldGroup>
            <div className="models__form-grid">
              <TextField label="名称" value={providerForm.name} required placeholder="请输入服务名称" onChange={(value) => updateProviderForm('name', value)} />
              <TextField label="供应商" value={providerForm.vendor} placeholder="例如 tianyi / openai" onChange={(value) => updateProviderForm('vendor', value)} />
              <TextField label="Base URL" value={providerForm.base_url} required mono placeholder="https://" onChange={(value) => updateProviderForm('base_url', value)} />
              <TextField label="模型列表地址" value={providerForm.models_url} mono placeholder="可留空，由服务自动发现" onChange={(value) => updateProviderForm('models_url', value)} />
              <TextField label="API Key" value={providerForm.api_key} type="password" autoComplete="new-password" placeholder="如后端要求请填写" onChange={(value) => updateProviderForm('api_key', value)} />
            </div>
            <div className="models__form-grid">
              <FieldGroup label="类型">
                <Segmented
                  label="服务类型"
                  value={providerForm.kind}
                  options={[{ value: 'official', label: '官方' }, { value: 'relay', label: '转接' }]}
                  onChange={(value) => updateProviderForm('kind', value)}
                />
              </FieldGroup>
              <FieldGroup label="协议">
                <Segmented
                  label="协议"
                  value={providerForm.protocol}
                  options={[{ value: 'openai', label: 'OpenAI' }, { value: 'anthropic', label: 'Anthropic' }]}
                  onChange={(value) => updateProviderForm('protocol', value)}
                />
              </FieldGroup>
              <FieldGroup label="模型来源">
                <Segmented
                  label="模型来源"
                  value={providerForm.model_source}
                  options={[{ value: 'auto', label: '自动发现' }, { value: 'static', label: '静态列表' }]}
                  onChange={(value) => updateProviderForm('model_source', value)}
                />
              </FieldGroup>
            </div>
            <ErrorAlert message={providerError} />
            <div className="models__form-actions">
              <button className="cv-button cv-button--ghost" type="button" onClick={() => setProviderPanel('none')}>取消</button>
              <button className="cv-button cv-button--primary" type="submit">保存并检测模型</button>
            </div>
          </form>
        )}

        {detailProvider && (
          <section className="models__detail">
            <div className="models__detail-head">
              <div className="models__detail-title">
                <button className="cv-icon-button" type="button" aria-label="返回模型服务列表" title="返回模型服务列表" onClick={closeProviderModels}>←</button>
                <div className="models__detail-heading">
                  <h4 className="models__section-title">{detailProvider.name}</h4>
                  <p className="models__detail-sub">
                    服务 ID <span className="cv-mono">{detailProvider.id}</span>
                  </p>
                </div>
              </div>
              <StatusPill label={statusLabel(detailProvider.status, detailProvider.last_error)} tone={statusTone(detailProvider.status, detailProvider.last_error)} />
            </div>
            <div className="models__summary">
              <span><span className="cv-mono">{detailModels.length}</span> 个模型</span>
              <span>检测于 <span className="cv-mono">{timeOf(detailProvider.last_checked_at)}</span></span>
              {detailLoading && <span>正在加载…</span>}
            </div>
            <ErrorAlert message={detailError} />
            <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
              <table className="cv-table">
                <thead>
                  <tr>
                    <th scope="col">调用名</th>
                    <th scope="col">显示名</th>
                    <th scope="col">Call ID</th>
                    <th scope="col">上下文</th>
                    <th scope="col">能力</th>
                    <th scope="col">可用</th>
                    <th scope="col">检测时间</th>
                  </tr>
                </thead>
                <tbody>
                  {detailModels.length === 0 ? (
                    <tr>
                      <td colSpan={7}>
                        <div className="models__empty">{detailLoading ? '正在读取模型列表…' : '暂无模型数据。'}</div>
                      </td>
                    </tr>
                  ) : (
                    detailModels.map((model) => (
                      <tr key={modelRef(model) || model.call_name}>
                        <td><span className="cv-mono">{model.call_name}</span></td>
                        <td>{display(model.display_name)}</td>
                        <td><span className="cv-mono">{display(model.call_id)}</span></td>
                        <td><span className="cv-mono">{contextOf(model.context_size)}</span></td>
                        <td>{capabilityText(model)}</td>
                        <td>
                          <StatusPill label={model.available ? '可用' : '异常'} tone={model.available ? 'success' : 'danger'} />
                        </td>
                        <td><span className="cv-mono">{timeOf(model.checked_at)}</span></td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}

        <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table">
            <thead>
              <tr>
                <th scope="col">名称</th>
                <th scope="col">类型</th>
                <th scope="col">供应商</th>
                <th scope="col">协议</th>
                <th scope="col">Base URL</th>
                <th scope="col">Key 掩码</th>
                <th scope="col">状态</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              {providers.length === 0 ? (
                <tr>
                  <td colSpan={8}>
                    <div className="models__empty">{loading ? '正在读取模型服务…' : '暂无模型服务，请新建或选择天翼预设。'}</div>
                  </td>
                </tr>
              ) : (
                providers.map((provider) => (
                  <Fragment key={provider.id}>
                    <tr>
                      <td>{provider.name}</td>
                      <td>{kindLabel(provider.kind)}</td>
                      <td><span className="cv-mono">{display(provider.vendor)}</span></td>
                      <td><span className="cv-mono">{display(provider.protocol)}</span></td>
                      <td><span className="cv-mono">{display(provider.base_url)}</span></td>
                      <td>
                        <span className="cv-mono">
                          {provider.api_key_configured ? display(provider.api_key_masked) : '未配置'}
                        </span>
                      </td>
                      <td>
                        <StatusPill
                          label={statusLabel(provider.status, provider.last_error)}
                          tone={statusTone(provider.status, provider.last_error)}
                        />
                      </td>
                      <td>
                        <div className="cv-table__actions">
                          <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => openProviderModels(provider)}>模型</button>
                          <button
                            className="cv-button cv-button--ghost cv-button--sm"
                            type="button"
                            disabled={busyKey === `provider:${provider.id}`}
                            onClick={() => void handleRefreshProvider(provider)}
                          >
                            检查
                          </button>
                          <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => openProviderEdit(provider)}>编辑</button>
                          <button className="cv-button cv-button--danger cv-button--sm" type="button" onClick={() => setDeleteTarget({ kind: 'provider', provider })}>删除</button>
                        </div>
                      </td>
                    </tr>
                    {providerPanel === 'edit' && editingProviderId === provider.id && (
                      <tr className="models__edit-row">
                        <td colSpan={8}>
                          <div className="models__inline-form">
                            <div className="models__form-grid">
                              <TextField label="名称" value={providerForm.name} onChange={(value) => updateProviderForm('name', value)} />
                              <TextField label="供应商" value={providerForm.vendor} disabled onChange={() => {}} />
                              <TextField label="Base URL" value={providerForm.base_url} mono onChange={(value) => updateProviderForm('base_url', value)} />
                              <TextField label="模型列表地址" value={providerForm.models_url} mono onChange={(value) => updateProviderForm('models_url', value)} />
                              <TextField label="API Key" value={providerForm.api_key} type="password" autoComplete="new-password" placeholder="留空表示保持原值" onChange={(value) => updateProviderForm('api_key', value)} />
                            </div>
                            <div className="models__form-grid">
                              <FieldGroup label="类型">
                                <Segmented label="服务类型" value={providerForm.kind} disabled options={[{ value: 'official', label: '官方' }, { value: 'relay', label: '转接' }]} onChange={(value) => updateProviderForm('kind', value)} />
                              </FieldGroup>
                              <FieldGroup label="协议">
                                <Segmented label="协议" value={providerForm.protocol} options={[{ value: 'openai', label: 'OpenAI' }, { value: 'anthropic', label: 'Anthropic' }]} onChange={(value) => updateProviderForm('protocol', value)} />
                              </FieldGroup>
                              <FieldGroup label="模型来源">
                                <Segmented label="模型来源" value={providerForm.model_source} options={[{ value: 'auto', label: '自动发现' }, { value: 'static', label: '静态列表' }]} onChange={(value) => updateProviderForm('model_source', value)} />
                              </FieldGroup>
                            </div>
                            <p className="models__hint">类型与供应商创建后不可修改；修改密钥时留空表示保持原值。</p>
                            <ErrorAlert message={providerError} />
                            <div className="models__form-actions">
                              <button className="cv-button cv-button--ghost" type="button" onClick={() => setProviderPanel('none')}>取消</button>
                              <button className="cv-button cv-button--primary" type="button" onClick={() => void handleSaveProvider(provider)}>保存</button>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="models__section cv-card cv-card--panel">
        <div className="models__section-head">
          <h3 className="models__section-title">CLI 绑定</h3>
          {bindingPanel === 'none' && (
            <button className="cv-button cv-button--primary cv-button--sm" type="button" onClick={openBindingCreate}>新建绑定</button>
          )}
          <span className="cv-field__helper">
            共 <span className="cv-mono">{bindings.length}</span> 项
          </span>
        </div>

        {bindingPanel === 'create' && (
          <div className="models__form">
            <div className="models__section-head">
              <h4 className="models__section-title">新建 CLI 绑定</h4>
              <span className="cv-field__helper">默认模型可稍后修改。</span>
            </div>
            <div className="models__form-grid">
              <FieldGroup label="CLI">
                <OptionSelect options={cliOptions} value={bindingForm.cli_key} label="选择 CLI" placeholder="选择 CLI" onChange={(value) => setBindingForm((previous) => ({ ...previous, cli_key: value }))} />
              </FieldGroup>
              <FieldGroup label="模型服务">
                <OptionSelect
                  options={providerOptions}
                  value={bindingForm.provider_id}
                  label="选择模型服务"
                  placeholder="选择模型服务"
                  onChange={(value) => {
                    setBindingForm((previous) => ({ ...previous, provider_id: value, default_model_id: '' }))
                    loadFormModels(value)
                  }}
                />
              </FieldGroup>
              <TextField label="优先级" value={bindingForm.priority} type="number" onChange={(value) => setBindingForm((previous) => ({ ...previous, priority: value }))} />
              <FieldGroup label="启用">
                <Segmented label="启用" value={bindingForm.enabled ? 'enabled' : 'disabled'} options={[{ value: 'enabled', label: '启用' }, { value: 'disabled', label: '停用' }]} onChange={(value) => setBindingForm((previous) => ({ ...previous, enabled: value === 'enabled' }))} />
              </FieldGroup>
              {bindingForm.provider_id && (
                <FieldGroup label="默认模型">
                  <OptionSelect
                    options={formModelOptions}
                    value={bindingForm.default_model_id}
                    label="选择默认模型"
                    placeholder={formModelsLoading ? '正在加载模型…' : '选择默认模型'}
                    onChange={(value) => setBindingForm((previous) => ({ ...previous, default_model_id: value }))}
                  />
                </FieldGroup>
              )}
            </div>
            <ErrorAlert message={bindingError} />
            <div className="models__form-actions">
              <button className="cv-button cv-button--ghost" type="button" onClick={() => setBindingPanel('none')}>取消</button>
              <button className="cv-button cv-button--primary" type="button" disabled={!bindingForm.cli_key || !bindingForm.provider_id} onClick={() => void handleCreateBinding()}>创建绑定</button>
            </div>
          </div>
        )}

        <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
          <table className="cv-table">
            <thead>
              <tr>
                <th scope="col">CLI</th>
                <th scope="col">模型服务</th>
                <th scope="col">优先级</th>
                <th scope="col">启用</th>
                <th scope="col">默认模型</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              {bindings.length === 0 ? (
                <tr>
                  <td colSpan={6}>
                    <div className="models__empty">{loading ? '正在读取绑定关系…' : '暂无绑定，请先创建。'}</div>
                  </td>
                </tr>
              ) : (
                bindings.map((binding) => (
                  <Fragment key={binding.id}>
                    <tr>
                      <td><span className="cv-mono">{cliOptions.find((option) => option.value === binding.cli_key)?.label ?? binding.cli_key}</span></td>
                      <td>{binding.provider_name || providerOptions.find((option) => option.value === binding.provider_id)?.label || binding.provider_id}</td>
                      <td><span className="cv-mono">{binding.priority}</span></td>
                      <td>
                        <StatusPill label={binding.enabled ? '已启用' : '已停用'} tone={binding.enabled ? 'success' : 'warning'} />
                      </td>
                      <td><span className="cv-mono">{display(binding.default_model_id)}</span></td>
                      <td>
                        <div className="cv-table__actions">
                          <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => openBindingEdit(binding)}>编辑</button>
                          <button
                            className="cv-button cv-button--ghost cv-button--sm"
                            type="button"
                            disabled={busyKey === `binding:${binding.id}`}
                            onClick={() => void handleToggleBinding(binding)}
                          >
                            {binding.enabled ? '停用' : '启用'}
                          </button>
                          <button className="cv-button cv-button--danger cv-button--sm" type="button" onClick={() => setDeleteTarget({ kind: 'binding', binding })}>删除</button>
                        </div>
                      </td>
                    </tr>
                    {bindingPanel === 'edit' && editingBindingId === binding.id && (
                      <tr className="models__edit-row">
                        <td colSpan={6}>
                          <div className="models__inline-form">
                            <div className="models__form-grid">
                              <TextField label="优先级" value={bindingForm.priority} type="number" onChange={(value) => setBindingForm((previous) => ({ ...previous, priority: value }))} />
                              <FieldGroup label="启用">
                                <Segmented label="启用" value={bindingForm.enabled ? 'enabled' : 'disabled'} options={[{ value: 'enabled', label: '启用' }, { value: 'disabled', label: '停用' }]} onChange={(value) => setBindingForm((previous) => ({ ...previous, enabled: value === 'enabled' }))} />
                              </FieldGroup>
                              <FieldGroup label="默认模型">
                                <OptionSelect
                                  options={formModelOptions}
                                  value={bindingForm.default_model_id}
                                  label="选择默认模型"
                                  placeholder={formModelsLoading ? '正在加载模型…' : '选择默认模型'}
                                  onChange={(value) => setBindingForm((previous) => ({ ...previous, default_model_id: value }))}
                                />
                              </FieldGroup>
                            </div>
                            <ErrorAlert message={bindingError} />
                            <div className="models__form-actions">
                              <button className="cv-button cv-button--ghost" type="button" onClick={() => setBindingPanel('none')}>取消</button>
                              <button className="cv-button cv-button--primary" type="button" onClick={() => void handleSaveBinding(binding)}>保存</button>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {deleteTarget && (
        <div className="cv-dialog__overlay">
          <div className="cv-dialog cv-dialog--sm" role="dialog" aria-modal="true" aria-label={deleteTarget.kind === 'provider' ? '删除模型服务' : '删除 CLI 绑定'}>
            <div className="cv-dialog__header">
              <h3 className="cv-dialog__title">{deleteTarget.kind === 'provider' ? '删除模型服务' : '删除 CLI 绑定'}</h3>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              <p className="cv-dialog__description">
                将删除 <span className="cv-mono">{deleteTarget.kind === 'provider' ? deleteTarget.provider.name : deleteTarget.binding.id}</span>，此操作不可撤销。
              </p>
              <ErrorAlert message={deleteError} />
            </div>
            <div className="cv-dialog__footer">
              <button className="cv-button cv-button--ghost" type="button" disabled={deleting} onClick={() => setDeleteTarget(null)}>取消</button>
              <button className="cv-button cv-button--danger" type="button" disabled={deleting} onClick={() => void handleConfirmDelete()}>删除</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
