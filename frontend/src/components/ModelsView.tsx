import { Fragment, useEffect, useRef, useState } from 'react'
import {
  ChatApiError,
  createSource,
  deleteSource,
  listModels,
  listPresets,
  listSources,
  refreshSource,
  updateSource,
  type CreateSourcePayload,
  type ModelItem,
  type ModelPreset,
  type ModelSource,
  type UpdateSourcePayload,
} from '../api/models'

type DetailTab = 'basic' | 'models' | 'apiKey'
type SourceTone = 'success' | 'warning' | 'danger'
type CreateForm = {
  name: string
  base_url: string
  models_url: string
  api_key: string
  enabled: boolean
}
type EditForm = { name: string; base_url: string; models_url: string; api_key: string }

const TABS: { key: DetailTab; label: string }[] = [
  { key: 'basic', label: '基本信息' },
  { key: 'models', label: '模型列表' },
  { key: 'apiKey', label: 'API Key' },
]

const CLAUDE_INSTALL_COMMAND = 'npm install -g @anthropic-ai/claude-code@latest --no-fund --no-audit'

const DANGER_STATUSES = new Set([
  'error',
  'failed',
  'failure',
  'invalid',
  'unhealthy',
  'unavailable',
  'danger',
  'expired',
  '异常',
  '失效',
])
const WARNING_STATUSES = new Set([
  'warning',
  'degraded',
  'unchecked',
  'unknown',
  'pending',
  'missing',
  'not_configured',
  'disabled',
  '待检查',
  '停用',
  '未配置',
])
const SUCCESS_STATUSES = new Set([
  'success',
  'ok',
  'healthy',
  'normal',
  'active',
  'ready',
  'configured',
  '正常',
  '可用',
  '启用',
])
const STATUS_LABELS: Record<string, string> = {
  error: '异常',
  failed: '异常',
  failure: '异常',
  invalid: '异常',
  unhealthy: '异常',
  danger: '异常',
  expired: '已失效',
  warning: '待检查',
  degraded: '待检查',
  unchecked: '待检查',
  unknown: '待检查',
  pending: '待检查',
  missing: '未配置',
  not_configured: '未配置',
  success: '正常',
  ok: '正常',
  healthy: '正常',
  normal: '正常',
  active: '正常',
  ready: '正常',
  configured: '正常',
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
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function contextOf(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN')
}

function normalizedStatus(value: string | null | undefined): string {
  return (value ?? '').trim().toLowerCase()
}

function sourceTone(source: ModelSource): SourceTone {
  const status = normalizedStatus(source.status)
  if (!source.enabled) return 'warning'
  if (DANGER_STATUSES.has(status)) return 'danger'
  if (WARNING_STATUSES.has(status)) return 'warning'
  if (source.last_error) return 'danger'
  if (SUCCESS_STATUSES.has(status)) return 'success'
  return 'warning'
}

function sourceStatusLabel(source: ModelSource): string {
  if (!source.enabled) return '已停用'
  if (source.last_error) return '异常'
  const status = normalizedStatus(source.status)
  const known = STATUS_LABELS[status]
  if (known) return known
  return source.status ? source.status : '待检查'
}

function presetOf(presets: ModelPreset[], key: string | null): ModelPreset | undefined {
  if (!key) return undefined
  return presets.find((preset) => preset.key === key)
}

function createFormFromPreset(presets: ModelPreset[], key: string): CreateForm {
  const preset = presetOf(presets, key)
  return {
    name: preset?.label ?? '',
    base_url: preset?.base_url ?? '',
    models_url: preset?.models_url ?? '',
    api_key: '',
    enabled: true,
  }
}

function StatusPill({ label, tone }: { label: string; tone: SourceTone }) {
  return (
    <span className={`cv-status cv-status--${tone}`} role="status">
      <span className="cv-status__dot" aria-hidden="true" />
      <span className="cv-status__label">{label}</span>
    </span>
  )
}

function PresetSelect({
  presets,
  value,
  label,
  placeholder,
  onChange,
}: {
  presets: ModelPreset[]
  value: string
  label: string
  placeholder: string
  onChange: (value: string) => void
}) {
  const [open, setOpen] = useState(false)
  const selected = presetOf(presets, value)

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
        onClick={() => setOpen((previous) => !previous)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') setOpen(false)
        }}
      >
        <span className={`cv-select__value ${selected ? '' : 'cv-select__value--placeholder'}`}>
          {selected?.label ?? placeholder}
        </span>
        <span className="cv-select__chevron" aria-hidden="true">
          ▾
        </span>
      </button>
      {open && (
        <div className="cv-menu cv-scrollbar-thin" role="listbox" aria-label={label}>
          {presets.length === 0 ? (
            <span className="models__select-empty">暂无 CLI 预设</span>
          ) : (
            presets.map((preset) => (
              <button
                className={`cv-menu-item ${preset.key === value ? 'cv-menu-item--selected' : ''}`}
                key={preset.key}
                type="button"
                role="option"
                aria-selected={preset.key === value}
                onClick={() => {
                  onChange(preset.key)
                  setOpen(false)
                }}
              >
                <span>{preset.label}</span>
              </button>
            ))
          )}
        </div>
      )}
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
  autoComplete,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  type?: 'text' | 'password'
  mono?: boolean
  required?: boolean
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
        autoComplete={autoComplete}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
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

export function ModelsView() {
  const [presets, setPresets] = useState<ModelPreset[]>([])
  const [sources, setSources] = useState<ModelSource[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selectedPreset, setSelectedPreset] = useState('')
  const [creating, setCreating] = useState(false)
  const [createForm, setCreateForm] = useState<CreateForm>(() => ({
    name: '',
    base_url: '',
    models_url: '',
    api_key: '',
    enabled: true,
  }))
  const [createError, setCreateError] = useState<string | null>(null)
  const [savingCreate, setSavingCreate] = useState(false)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [activeTab, setActiveTab] = useState<DetailTab>('basic')
  const [models, setModels] = useState<ModelItem[]>([])
  const [modelsLoading, setModelsLoading] = useState(false)
  const [modelsError, setModelsError] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [busySourceId, setBusySourceId] = useState<string | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editForm, setEditForm] = useState<EditForm>(() => ({
    name: '',
    base_url: '',
    models_url: '',
    api_key: '',
  }))
  const [editError, setEditError] = useState<string | null>(null)
  const [savingEdit, setSavingEdit] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<ModelSource | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const detailRequest = useRef(0)

  useEffect(() => {
    let active = true
    const controller = new AbortController()
    Promise.all([listPresets(controller.signal), listSources(controller.signal)])
      .then(([presetList, sourceList]) => {
        if (!active) return
        setPresets(presetList)
        setSources(sourceList)
        setSelectedPreset((previous) => previous || presetList[0]?.key || '')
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

  const detailSource = sources.find((source) => source.id === detailId) ?? null
  const detailPreset = detailSource ? presetOf(presets, detailSource.preset) : undefined
  const detailCli = detailSource?.cli_label || detailPreset?.label || detailSource?.preset || '—'

  const upsertSource = (source: ModelSource) => {
    setSources((previous) => {
      const index = previous.findIndex((item) => item.id === source.id)
      if (index < 0) return [...previous, source]
      const next = [...previous]
      next[index] = source
      return next
    })
  }

  const applyPresetToCreateForm = (key: string) => {
    const preset = presetOf(presets, key)
    setCreateForm((previous) => ({
      ...previous,
      name: preset?.label ?? previous.name,
      base_url: preset?.base_url ?? '',
      models_url: preset?.models_url ?? '',
    }))
  }

  const handlePresetChange = (key: string) => {
    setSelectedPreset(key)
    if (creating) applyPresetToCreateForm(key)
  }

  const openCreateForm = () => {
    const key = selectedPreset || presets[0]?.key || ''
    setSelectedPreset(key)
    setCreateForm(createFormFromPreset(presets, key))
    setCreateError(null)
    setDetailError(null)
    setEditingId(null)
    setDetailId(null)
    detailRequest.current += 1
    setModels([])
    setActiveTab('basic')
    setCreating(true)
  }

  const cancelCreate = () => {
    setCreating(false)
    setCreateError(null)
  }

  const handleCreate = async () => {
    setCreateError(null)
    setSavingCreate(true)
    try {
      const payload: CreateSourcePayload = {
        preset: selectedPreset,
        name: createForm.name,
        base_url: createForm.base_url,
        models_url: createForm.models_url,
        api_key: createForm.api_key,
        enabled: createForm.enabled,
      }
      const result = await createSource(payload)
      upsertSource(result.source)
      detailRequest.current += 1
      setModels(result.models)
      setModelsError(null)
      setCreating(false)
      setDetailId(result.source.id)
      setActiveTab('models')
    } catch (error) {
      setCreateError(errorMessage(error))
    } finally {
      setSavingCreate(false)
    }
  }

  const openDetail = async (source: ModelSource) => {
    const requestId = ++detailRequest.current
    setCreating(false)
    setDetailId(source.id)
    setActiveTab('basic')
    setEditingId(null)
    setDetailError(null)
    setModelsError(null)
    setModels([])
    setModelsLoading(true)
    try {
      const loaded = await listModels(source.id)
      if (detailRequest.current === requestId) setModels(loaded)
    } catch (error) {
      if (detailRequest.current === requestId) setModelsError(errorMessage(error))
    } finally {
      if (detailRequest.current === requestId) setModelsLoading(false)
    }
  }

  const closeDetail = () => {
    detailRequest.current += 1
    setDetailId(null)
    setEditingId(null)
    setDetailError(null)
    setModelsError(null)
    setModels([])
    setActiveTab('basic')
  }

  const handleRefresh = async (source: ModelSource) => {
    setDetailError(null)
    setBusySourceId(source.id)
    try {
      const result = await refreshSource(source.id)
      upsertSource(result.source)
      setModels(result.models)
      setModelsError(null)
    } catch (error) {
      setDetailError(errorMessage(error))
    } finally {
      setBusySourceId(null)
    }
  }

  const handleSetDefault = async (model: ModelItem) => {
    if (!detailSource) return
    setDetailError(null)
    setBusySourceId(detailSource.id)
    try {
      const result = await updateSource(detailSource.id, { selected_model_id: model.id })
      upsertSource(result.source)
      setModels(result.models)
    } catch (error) {
      setDetailError(errorMessage(error))
    } finally {
      setBusySourceId(null)
    }
  }

  const startEdit = (source: ModelSource) => {
    setEditingId(source.id)
    setEditForm({
      name: source.name,
      base_url: source.base_url,
      models_url: source.models_url,
      api_key: '',
    })
    setEditError(null)
    setDetailError(null)
  }

  const cancelEdit = () => {
    setEditingId(null)
    setEditError(null)
  }

  const handleSaveEdit = async (source: ModelSource) => {
    setEditError(null)
    setSavingEdit(true)
    const payload: UpdateSourcePayload = {}
    if (editForm.name) payload.name = editForm.name
    if (editForm.base_url) payload.base_url = editForm.base_url
    if (editForm.models_url) payload.models_url = editForm.models_url
    if (editForm.api_key) payload.api_key = editForm.api_key
    try {
      const result = await updateSource(source.id, payload)
      upsertSource(result.source)
      setModels(result.models)
      setEditingId(null)
    } catch (error) {
      setEditError(errorMessage(error))
    } finally {
      setSavingEdit(false)
    }
  }

  const handleToggleEnabled = async (source: ModelSource) => {
    setDetailError(null)
    setBusySourceId(source.id)
    try {
      const result = await updateSource(source.id, { enabled: !source.enabled })
      upsertSource(result.source)
      setModels(result.models)
    } catch (error) {
      setDetailError(errorMessage(error))
    } finally {
      setBusySourceId(null)
    }
  }

  const openDelete = (source: ModelSource) => {
    setDeleteTarget(source)
    setDeleteError(null)
  }

  const confirmDelete = async () => {
    if (!deleteTarget) return
    setDeleteError(null)
    setDeleting(true)
    try {
      await deleteSource(deleteTarget.id)
      setSources((previous) => previous.filter((source) => source.id !== deleteTarget.id))
      if (detailId === deleteTarget.id) closeDetail()
      setDeleteTarget(null)
    } catch (error) {
      setDeleteError(errorMessage(error))
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div className="models">
      <div className="models__head">
        <h2 className="models__title">模型 CLI 配置</h2>
        <p className="models__sub">运行时在本机调用的各类大模型 CLI 安装情况、描述管理、版本。</p>
      </div>

      <ErrorAlert message={loadError} />

      <div className="models__toolbar">
        <PresetSelect
          presets={presets}
          value={selectedPreset}
          label="CLI 类型"
          placeholder="选择 CLI"
          onChange={handlePresetChange}
        />
        {!creating && !detailSource && (
          <button
            className="cv-button cv-button--primary"
            type="button"
            disabled={!selectedPreset || loading}
            onClick={openCreateForm}
          >
            添加
          </button>
        )}
      </div>

      {creating ? (
        <form
          className="models__form cv-card cv-card--panel"
          onSubmit={(event) => {
            event.preventDefault()
            void handleCreate()
          }}
        >
          <div className="models__section-head">
            <h3 className="models__section-title">添加模型配置</h3>
            <span className="cv-field__helper">保存后会立即拉取模型列表。</span>
          </div>
          <ErrorAlert message={createError} />
          <PresetSelect
            presets={presets}
            value={selectedPreset}
            label="CLI 预设"
            placeholder="选择预设"
            onChange={handlePresetChange}
          />
          <div className="models__form-grid">
            <TextField
              label="名称"
              value={createForm.name}
              placeholder="请输入配置名称"
              required
              onChange={(value) => setCreateForm((previous) => ({ ...previous, name: value }))}
            />
            <TextField
              label="访问地址"
              value={createForm.base_url}
              placeholder="可留空，使用预设地址"
              mono
              onChange={(value) => setCreateForm((previous) => ({ ...previous, base_url: value }))}
            />
            <TextField
              label="模型列表地址"
              value={createForm.models_url}
              placeholder="GET 地址"
              mono
              required
              onChange={(value) => setCreateForm((previous) => ({ ...previous, models_url: value }))}
            />
            <TextField
              label="API Key"
              type="password"
              value={createForm.api_key}
              placeholder="如后端要求请填写"
              autoComplete="new-password"
              onChange={(value) => setCreateForm((previous) => ({ ...previous, api_key: value }))}
            />
          </div>
          <div className="models__form-actions">
            <button className="cv-button cv-button--ghost" type="button" onClick={cancelCreate}>
              取消
            </button>
            <button className="cv-button cv-button--primary" type="submit" disabled={savingCreate}>
              保存并检测模型
            </button>
          </div>
        </form>
      ) : detailSource ? (
        <section className="models__detail cv-card cv-card--panel">
          <div className="models__detail-head">
            <div className="models__detail-title">
              <button
                className="cv-icon-button"
                type="button"
                aria-label="返回模型配置列表"
                title="返回模型配置列表"
                onClick={closeDetail}
              >
                ←
              </button>
              <div className="models__detail-heading">
                <h3 className="models__section-title">{detailSource.name}</h3>
                <p className="models__detail-sub">
                  CLI <span className="cv-mono">{detailCli}</span>
                </p>
              </div>
            </div>
            <StatusPill label={sourceStatusLabel(detailSource)} tone={sourceTone(detailSource)} />
          </div>

          <div className="cv-segmented models__tabs" role="tablist" aria-label="模型配置详情">
            {TABS.map((tab) => (
              <button
                className={`cv-segmented__item ${activeTab === tab.key ? 'cv-segmented__item--active' : ''}`}
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.key}
                onClick={() => setActiveTab(tab.key)}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <ErrorAlert message={detailError} />

          {activeTab === 'basic' && (
            <div className="models__tab-panel">
              <div className="models__info-grid">
                <div className="models__info-item">
                  <span className="cv-field__label">CLI</span>
                  <span className="models__info-value cv-mono">{detailCli}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">名称</span>
                  <span className="models__info-value">{detailSource.name}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">访问地址</span>
                  <span className="models__info-value cv-mono">{display(detailSource.base_url)}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">模型列表地址</span>
                  <span className="models__info-value cv-mono">{display(detailSource.models_url)}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">启用状态</span>
                  <StatusPill
                    label={detailSource.enabled ? '已启用' : '已停用'}
                    tone={detailSource.enabled ? 'success' : 'warning'}
                  />
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">模型数</span>
                  <span className="models__info-value cv-mono">{detailSource.model_count}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">创建时间</span>
                  <span className="models__info-value cv-mono">{timeOf(detailSource.created_at)}</span>
                </div>
                <div className="models__info-item">
                  <span className="cv-field__label">更新时间</span>
                  <span className="models__info-value cv-mono">{timeOf(detailSource.updated_at)}</span>
                </div>
              </div>
              {detailPreset?.cli_program === 'claude' && (
                <div className="models__install">
                  <span className="cv-field__label">安装命令</span>
                  <code className="cv-mono">{CLAUDE_INSTALL_COMMAND}</code>
                </div>
              )}
              {detailSource.last_error && (
                <div className="cv-alert cv-alert--danger cv-alert--multiline models__alert" role="alert">
                  {detailSource.last_error}
                </div>
              )}
            </div>
          )}

          {activeTab === 'models' && (
            <div className="models__tab-panel">
              <div className="models__summary">
                <span>
                  <span className="cv-mono">{models.length}</span> 个模型
                </span>
                <span>
                  来源: GET <span className="cv-mono">{display(detailSource.models_url)}</span>
                </span>
                <span>
                  更新于 <span className="cv-mono">{timeOf(detailSource.last_fetched_at)}</span>
                </span>
                {modelsLoading && <span>正在加载…</span>}
              </div>
              <ErrorAlert message={modelsError} />
              <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
                <table className="cv-table">
                  <thead>
                    <tr>
                      <th scope="col">模型</th>
                      <th scope="col">描述</th>
                      <th scope="col">默认</th>
                      <th scope="col">上下文</th>
                      <th scope="col">推理</th>
                      <th scope="col">状态</th>
                      <th scope="col">检测时间</th>
                      <th scope="col">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {models.length === 0 ? (
                      <tr>
                        <td colSpan={8}>
                          <div className="models__empty">{modelsLoading ? '正在读取模型列表…' : '暂无模型数据。'}</div>
                        </td>
                      </tr>
                    ) : (
                      models.map((model) => {
                        const isDefault = detailSource.selected_model_id === model.id
                        return (
                          <tr key={model.id}>
                            <td>
                              <span className="cv-mono">{model.name}</span>
                            </td>
                            <td>{display(model.description)}</td>
                            <td>{isDefault ? '默认' : '—'}</td>
                            <td>
                              <span className="cv-mono">{contextOf(model.context_length)}</span>
                            </td>
                            <td>{model.supports_reasoning ? '支持' : '—'}</td>
                            <td>
                              <StatusPill
                                label={model.available ? '可用' : '异常'}
                                tone={model.available ? 'success' : 'danger'}
                              />
                            </td>
                            <td>
                              <span className="cv-mono">{timeOf(model.checked_at)}</span>
                            </td>
                            <td>
                              <div className="cv-table__actions">
                                <button
                                  className="cv-button cv-button--ghost cv-button--sm"
                                  type="button"
                                  disabled={isDefault || busySourceId === detailSource.id}
                                  onClick={() => void handleSetDefault(model)}
                                >
                                  设为默认
                                </button>
                              </div>
                            </td>
                          </tr>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {activeTab === 'apiKey' && (
            <div className="models__tab-panel">
              <p className="models__hint">运行时使用启用状态下、状态正常的配置；失效时可点击检查。密钥已脱敏保存。</p>
              <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
                <table className="cv-table">
                  <thead>
                    <tr>
                      <th scope="col">优先级</th>
                      <th scope="col">名称</th>
                      <th scope="col">访问地址</th>
                      <th scope="col">Key</th>
                      <th scope="col">状态</th>
                      <th scope="col">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sources.length === 0 ? (
                      <tr>
                        <td colSpan={6}>
                          <div className="models__empty">暂无配置。</div>
                        </td>
                      </tr>
                    ) : (
                      sources.map((source, index) => (
                        <Fragment key={source.id}>
                          <tr>
                            <td>
                              <span className="cv-mono">{index + 1}</span>
                            </td>
                            <td>{source.name}</td>
                            <td>
                              <span className="cv-mono">{display(source.base_url)}</span>
                            </td>
                            <td>
                              <span className="cv-mono">
                                {source.api_key_configured ? display(source.api_key_masked) : '未配置'}
                              </span>
                            </td>
                            <td>
                              <StatusPill label={sourceStatusLabel(source)} tone={sourceTone(source)} />
                            </td>
                            <td>
                              <div className="cv-table__actions">
                                <button
                                  className="cv-button cv-button--ghost cv-button--sm"
                                  type="button"
                                  disabled={busySourceId === source.id}
                                  onClick={() => void handleRefresh(source)}
                                >
                                  检查
                                </button>
                                <button
                                  className="cv-button cv-button--ghost cv-button--sm"
                                  type="button"
                                  onClick={() => (editingId === source.id ? cancelEdit() : startEdit(source))}
                                >
                                  {editingId === source.id ? '取消编辑' : '编辑'}
                                </button>
                                <button
                                  className="cv-button cv-button--ghost cv-button--sm"
                                  type="button"
                                  disabled={busySourceId === source.id}
                                  onClick={() => void handleToggleEnabled(source)}
                                >
                                  {source.enabled ? '停用' : '启用'}
                                </button>
                                <button
                                  className="cv-button cv-button--danger cv-button--sm"
                                  type="button"
                                  onClick={() => openDelete(source)}
                                >
                                  删除
                                </button>
                              </div>
                            </td>
                          </tr>
                          {editingId === source.id && (
                            <tr className="models__edit-row">
                              <td colSpan={6}>
                                <div className="models__inline-form">
                                  <div className="models__form-grid">
                                    <TextField
                                      label="名称"
                                      value={editForm.name}
                                      placeholder="留空表示保持原值"
                                      onChange={(value) => setEditForm((previous) => ({ ...previous, name: value }))}
                                    />
                                    <TextField
                                      label="访问地址"
                                      value={editForm.base_url}
                                      placeholder="留空表示保持原值"
                                      mono
                                      onChange={(value) => setEditForm((previous) => ({ ...previous, base_url: value }))}
                                    />
                                    <TextField
                                      label="模型列表地址"
                                      value={editForm.models_url}
                                      placeholder="留空表示保持原值"
                                      mono
                                      onChange={(value) =>
                                        setEditForm((previous) => ({ ...previous, models_url: value }))
                                      }
                                    />
                                    <TextField
                                      label="API Key"
                                      type="password"
                                      value={editForm.api_key}
                                      placeholder="留空表示保持原值"
                                      autoComplete="new-password"
                                      onChange={(value) =>
                                        setEditForm((previous) => ({ ...previous, api_key: value }))
                                      }
                                    />
                                  </div>
                                  <ErrorAlert message={editError} />
                                  <div className="models__form-actions">
                                    <button className="cv-button cv-button--ghost" type="button" onClick={cancelEdit}>
                                      取消
                                    </button>
                                    <button
                                      className="cv-button cv-button--primary"
                                      type="button"
                                      disabled={savingEdit}
                                      onClick={() => void handleSaveEdit(source)}
                                    >
                                      保存
                                    </button>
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
            </div>
          )}
        </section>
      ) : (
        <section className="models__list cv-card cv-card--panel">
          <div className="models__section-head">
            <h3 className="models__section-title">已配置 CLI</h3>
            <span className="cv-field__helper">
              共 <span className="cv-mono">{sources.length}</span> 项
            </span>
          </div>
          <div className="models__table-wrap cv-table-wrap cv-scrollbar-thin">
            <table className="cv-table">
              <thead>
                <tr>
                  <th scope="col">CLI</th>
                  <th scope="col">名称</th>
                  <th scope="col">状态</th>
                  <th scope="col">模型数</th>
                  <th scope="col">最近检查</th>
                  <th scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                {sources.length === 0 ? (
                  <tr>
                    <td colSpan={6}>
                      <div className="models__empty">
                        {loading ? '正在读取模型配置…' : '暂无已配置的 CLI，请选择预设后添加。'}
                      </div>
                    </td>
                  </tr>
                ) : (
                  sources.map((source) => {
                    const cli = source.cli_label || presetOf(presets, source.preset)?.label || source.preset
                    return (
                      <tr key={source.id}>
                        <td>
                          <span className="cv-mono">{cli}</span>
                        </td>
                        <td>{source.name}</td>
                        <td>
                          <StatusPill label={sourceStatusLabel(source)} tone={sourceTone(source)} />
                        </td>
                        <td>
                          <span className="cv-mono">{source.model_count}</span>
                        </td>
                        <td>
                          <span className="cv-mono">{timeOf(source.last_fetched_at)}</span>
                        </td>
                        <td>
                          <div className="cv-table__actions">
                            <button
                              className="cv-button cv-button--ghost cv-button--sm"
                              type="button"
                              onClick={() => void openDetail(source)}
                            >
                              详情
                            </button>
                            <button
                              className="cv-button cv-button--danger cv-button--sm"
                              type="button"
                              onClick={() => openDelete(source)}
                            >
                              删除
                            </button>
                          </div>
                        </td>
                      </tr>
                    )
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {deleteTarget && (
        <div className="cv-dialog__overlay">
          <div className="cv-dialog cv-dialog--sm" role="dialog" aria-modal="true" aria-label="删除模型配置">
            <div className="cv-dialog__header">
              <h3 className="cv-dialog__title">删除模型配置</h3>
            </div>
            <div className="cv-dialog__body cv-scrollbar-thin">
              <p className="cv-dialog__description">
                将删除 <span className="cv-mono">{deleteTarget.name}</span>，此操作不可撤销。
              </p>
              <ErrorAlert message={deleteError} />
            </div>
            <div className="cv-dialog__footer">
              <button
                className="cv-button cv-button--ghost"
                type="button"
                disabled={deleting}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                className="cv-button cv-button--danger"
                type="button"
                disabled={deleting}
                onClick={() => void confirmDelete()}
              >
                删除
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
