import { useCallback, useEffect, useRef, useState } from 'react'
import {
  createAutomation,
  describeError,
  disableAutomation,
  enableAutomation,
  fetchAutomation,
  listAutomationRuns,
  listAutomationTemplates,
  listAutomations,
  previewAutomation,
  resolveAutomationOverlap,
  updateAutomation,
  type Automation,
  type AutomationDetail,
  type AutomationPayload,
  type AutomationRun,
  type AutomationType,
  type InputTemplate,
  type PreviewPoint,
} from '../api/automations'

const POLL_MS = 5000
const HISTORY_LIMIT = 20
const MAX_NOTE = 2000

type Notice = { tone: 'error' | 'info'; text: string; retry?: () => void }
type DialogState = { mode: 'create' } | { mode: 'edit'; automation: Automation }
type FormState = {
  name: string
  goal: string
  criteria: string
  templateId: string | null
  type: AutomationType
  timezone: string
  runAt: string
  cron: string
}
type PreviewState = { signature: string; timezone: string; upcoming: PreviewPoint[] }

function timeOf(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString([], {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function isoToLocalInput(value: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function localInputToIso(value: string): string | null {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

function needsResolution(run: AutomationRun): boolean {
  return Boolean(run.blocking_run_id) || run.task_status === 'interrupted' || /interrupted/i.test(run.reason ?? '')
}

function scheduleSignature(form: FormState): string {
  return JSON.stringify({
    type: form.type,
    timezone: form.timezone.trim(),
    run_at: form.type === 'once' ? localInputToIso(form.runAt) : null,
    cron: form.type === 'recurring' ? form.cron.trim() : null,
  })
}

function validateForm(form: FormState): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!form.name.trim()) errors.name = '请填写名称'
  if (!form.goal.trim()) errors.goal = '请填写目标'
  if (!form.timezone.trim()) errors.timezone = '请填写 IANA 时区，例如 Asia/Shanghai'
  if (form.type === 'once') {
    if (!form.runAt) errors.runAt = '请选择运行时间'
    else if (!localInputToIso(form.runAt)) errors.runAt = '运行时间无效'
  } else if (!form.cron.trim()) {
    errors.cron = '请填写 Cron 表达式'
  } else if (form.cron.trim().split(/\s+/).length < 5) {
    errors.cron = 'Cron 表达式至少需要 5 个字段'
  }
  return errors
}

function FieldError({ message }: { message?: string }) {
  return message ? (
    <span className="cv-field__helper cv-field__helper--error" role="alert">
      {message}
    </span>
  ) : null
}

function StatusBadge({ label, tone }: { label: string; tone: string }) {
  return (
    <span className={`cv-status ${tone}`} role="status">
      <span className="cv-status__dot" aria-hidden="true" />
      <span className="cv-status__label">{label}</span>
    </span>
  )
}

type SelectOption = { value: string; label: string }

function SelectField({
  label,
  value,
  options,
  placeholder,
  helper,
  onChange,
}: {
  label: string
  value: string | null
  options: SelectOption[]
  placeholder: string
  helper?: string
  onChange: (value: string | null) => void
}) {
  const [open, setOpen] = useState(false)
  const selected = options.find((item) => item.value === value) ?? null

  return (
    <div className="cv-field">
      <span className="cv-field__label" id={`automation-select-${label}`}>
        {label}
      </span>
      <div
        className="automations__select"
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setOpen(false)
        }}
      >
        <button
          className={`cv-select ${open ? 'cv-select--open' : ''}`}
          type="button"
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-labelledby={`automation-select-${label}`}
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
            {options.map((item) => (
              <button
                className={`cv-menu-item ${item.value === value ? 'cv-menu-item--selected' : ''}`}
                key={item.value}
                type="button"
                role="option"
                aria-selected={item.value === value}
                onClick={() => {
                  onChange(item.value)
                  setOpen(false)
                }}
              >
                <span>{item.label}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      {helper && <span className="cv-field__helper">{helper}</span>}
    </div>
  )
}

function SchedulePreview({ points, timezone }: { points: PreviewPoint[]; timezone: string }) {
  return (
    <div className="automations__preview">
      <span className="cv-field__label">未来触发时间（最多 3 个）</span>
      <span className="cv-field__helper">
        时区 <span className="cv-mono">{timezone}</span>；UTC 与本地时间均由服务端计算。夏令时跳过的当地分钟不触发，回拨出现的当地分钟分别处理。
      </span>
      {points.length === 0 ? (
        <span className="cv-field__helper">当前没有可预览的未来时间。</span>
      ) : (
        points.map((point, index) => (
          <div className="automations__preview-row" key={`${point.utc}-${index}`}>
            <span className="automations__preview-index cv-mono">{index + 1}</span>
            <span>
              UTC <span className="cv-mono">{point.utc}</span>
            </span>
            <span>
              本地 <span className="cv-mono">{point.local}</span>
            </span>
          </div>
        ))
      )}
    </div>
  )
}

function AutomationDialog({
  automation,
  templates,
  onClose,
  onSaved,
}: {
  automation: Automation | null
  templates: InputTemplate[]
  onClose: () => void
  onSaved: (saved: Automation) => void
}) {
  const [form, setForm] = useState<FormState>(() => ({
    name: automation?.name ?? '',
    goal: automation?.goal ?? '',
    criteria: automation?.acceptance_criteria.join('\n') ?? '',
    templateId: automation?.input_template_id ?? null,
    type: automation?.type ?? 'once',
    timezone: automation?.timezone ?? 'Asia/Shanghai',
    runAt: isoToLocalInput(automation?.run_at ?? null),
    cron: automation?.cron ?? '',
  }))
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [preview, setPreview] = useState<PreviewState | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const alive = useRef(true)

  useEffect(() => () => {
    alive.current = false
  }, [])

  const update = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((previous) => ({ ...previous, [key]: value }))
    setErrors((previous) => ({ ...previous, [key]: '' }))
    setPreview(null)
    setPreviewError(null)
    setSaveError(null)
  }

  const runPreview = async () => {
    const nextErrors = validateForm(form)
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0) {
      setPreviewError('请先修正输入错误，再预览时间。')
      return
    }
    const signature = scheduleSignature(form)
    setPreviewBusy(true)
    setPreviewError(null)
    try {
      const result = await previewAutomation({
        type: form.type,
        timezone: form.timezone.trim(),
        run_at: form.type === 'once' ? localInputToIso(form.runAt) : null,
        cron: form.type === 'recurring' ? form.cron.trim() : null,
      })
      if (!alive.current) return
      setPreview({ signature, timezone: result.timezone, upcoming: result.upcoming.slice(0, 3) })
    } catch (cause) {
      if (!alive.current) return
      setPreview(null)
      setPreviewError(`预览失败：${describeError(cause)}，可重试。`)
    } finally {
      if (alive.current) setPreviewBusy(false)
    }
  }

  const save = async () => {
    const nextErrors = validateForm(form)
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length > 0) return
    if (preview?.signature !== scheduleSignature(form)) {
      setPreviewError('请先预览时间，再保存。')
      return
    }
    const payload: AutomationPayload = {
      name: form.name.trim(),
      goal: form.goal.trim(),
      acceptance_criteria: form.criteria
        .split('\n')
        .map((item) => item.trim())
        .filter(Boolean),
      input_template_id: form.templateId,
      type: form.type,
      timezone: form.timezone.trim(),
      run_at: form.type === 'once' ? localInputToIso(form.runAt) : null,
      cron: form.type === 'recurring' ? form.cron.trim() : null,
    }
    setSaving(true)
    setSaveError(null)
    try {
      const saved = automation
        ? await updateAutomation(automation.automation_id, payload)
        : await createAutomation(payload)
      if (alive.current) onSaved(saved)
    } catch (cause) {
      if (alive.current) setSaveError(`保存失败：${describeError(cause)}，修正后可直接重试。`)
    } finally {
      if (alive.current) setSaving(false)
    }
  }

  const templateOptions: SelectOption[] = [
    { value: '', label: '不使用模板' },
    ...templates.map((item) => ({ value: item.id, label: item.name })),
  ]
  const previewReady = preview?.signature === scheduleSignature(form)

  return (
    <div
      className="cv-dialog__overlay"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="cv-dialog cv-dialog--lg" role="dialog" aria-modal="true" aria-labelledby="automation-dialog-title">
        <div className="cv-dialog__header">
          <div>
            <h2 className="cv-dialog__title" id="automation-dialog-title">
              {automation ? '编辑自动化' : '新建自动化'}
            </h2>
            <p className="cv-dialog__description">保存前必须预览时间；修改计划后需要重新预览。</p>
          </div>
        </div>
        <div className="cv-dialog__body cv-scrollbar-thin">
          <div className="automations__form">
            <label className="cv-field">
              <span className="cv-field__label">名称</span>
              <span className="cv-field__control">
                <input
                  className="cv-input"
                  value={form.name}
                  placeholder="例如：每日汇总"
                  onChange={(event) => update('name', event.target.value)}
                />
              </span>
              <FieldError message={errors.name} />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">目标</span>
              <textarea
                className="cv-textarea"
                rows={3}
                value={form.goal}
                placeholder="描述希望自动完成的工作"
                onChange={(event) => update('goal', event.target.value)}
              />
              <FieldError message={errors.goal} />
            </label>
            <label className="cv-field">
              <span className="cv-field__label">验收要求（每行一条，可留空）</span>
              <textarea
                className="cv-textarea"
                rows={3}
                value={form.criteria}
                placeholder="例如：附带规则说明文件"
                onChange={(event) => update('criteria', event.target.value)}
              />
            </label>
            <SelectField
              label="输入模板"
              value={form.templateId ?? ''}
              options={templateOptions}
              placeholder="选择模板"
              helper="模板由服务端复制到任务工作区；页面不能指定程序、工作目录或凭据。"
              onChange={(value) => update('templateId', value || null)}
            />
            <div className="cv-field">
              <span className="cv-field__label">执行类型</span>
              <div className="cv-segmented" role="group" aria-label="执行类型">
                <button
                  className={`cv-segmented__item ${form.type === 'once' ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.type === 'once'}
                  onClick={() => update('type', 'once')}
                >
                  单次
                </button>
                <button
                  className={`cv-segmented__item ${form.type === 'recurring' ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.type === 'recurring'}
                  onClick={() => update('type', 'recurring')}
                >
                  周期
                </button>
              </div>
            </div>
            <label className="cv-field">
              <span className="cv-field__label">时区（IANA）</span>
              <span className="cv-field__control">
                <input
                  className="cv-input"
                  value={form.timezone}
                  placeholder="Asia/Shanghai"
                  onChange={(event) => update('timezone', event.target.value)}
                />
              </span>
              <span className="cv-field__helper">所有时间按该时区计算，预览同时给出 UTC 与本地时间。</span>
              <FieldError message={errors.timezone} />
            </label>
            {form.type === 'once' ? (
              <label className="cv-field">
                <span className="cv-field__label">运行时间（浏览器本地时间，保存时转换为 UTC）</span>
                <span className="cv-field__control">
                  <input
                    className="cv-input"
                    type="datetime-local"
                    value={form.runAt}
                    onChange={(event) => update('runAt', event.target.value)}
                  />
                </span>
                <FieldError message={errors.runAt} />
              </label>
            ) : (
              <label className="cv-field">
                <span className="cv-field__label">Cron 表达式（按上方时区解释）</span>
                <span className="cv-field__control">
                  <input
                    className="cv-input cv-mono"
                    value={form.cron}
                    placeholder="0 9 * * 1-5"
                    onChange={(event) => update('cron', event.target.value)}
                  />
                </span>
                <FieldError message={errors.cron} />
              </label>
            )}
            {preview && <SchedulePreview points={preview.upcoming} timezone={preview.timezone} />}
            {previewError && <FieldError message={previewError} />}
            {saveError && <FieldError message={saveError} />}
            <p className="cv-alert" role="status">
              编辑配置或停用自动化不会取消或修改已经创建的 Task，只影响后续触发。
            </p>
          </div>
        </div>
        <div className="cv-dialog__footer">
          <button className="cv-button cv-button--ghost" type="button" onClick={onClose}>
            取消
          </button>
          <button
            className="cv-button cv-button--secondary"
            type="button"
            disabled={previewBusy || saving}
            onClick={() => void runPreview()}
          >
            {previewBusy ? '预览中…' : previewReady ? '重新预览' : '预览时间'}
          </button>
          <button
            className="cv-button cv-button--primary"
            type="button"
            disabled={saving || !previewReady}
            onClick={() => void save()}
          >
            {saving ? '保存中…' : automation ? '保存修改' : '创建自动化'}
          </button>
        </div>
      </div>
    </div>
  )
}

function ResolveDialog({
  automationId,
  run,
  targetRunId,
  onClose,
  onResolved,
}: {
  automationId: string
  run: AutomationRun
  targetRunId: string
  onClose: () => void
  onResolved: (updated: AutomationRun) => void
}) {
  const [confirmed, setConfirmed] = useState(false)
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const alive = useRef(true)

  useEffect(() => () => {
    alive.current = false
  }, [])

  const trimmed = note.trim()
  const valid = confirmed && trimmed.length >= 1 && trimmed.length <= MAX_NOTE

  const submit = async () => {
    if (!valid || busy) return
    setBusy(true)
    setError(null)
    try {
      const updated = await resolveAutomationOverlap(automationId, targetRunId, trimmed)
      if (alive.current) onResolved(updated)
    } catch (cause) {
      if (alive.current) setError(`解除失败：${describeError(cause)}，可重试。`)
    } finally {
      if (alive.current) setBusy(false)
    }
  }

  return (
    <div
      className="cv-dialog__overlay cv-dialog__overlay--stacked"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="cv-dialog" role="dialog" aria-modal="true" aria-labelledby="resolve-dialog-title">
        <div className="cv-dialog__header">
          <div>
            <h2 className="cv-dialog__title" id="resolve-dialog-title">
              核查解除
            </h2>
            <p className="cv-dialog__description">
              待核查的创建记录 <span className="cv-mono">{targetRunId}</span> · 关联任务状态{' '}
              <span className="cv-mono">{run.task_status ?? '未知'}</span>
            </p>
          </div>
        </div>
        <div className="cv-dialog__body cv-scrollbar-thin">
          <p className="cv-alert cv-alert--danger" role="alert">
            这是人工责任确认，不是系统自动证明：只有你已人工确认旧任务停止，才应解除重叠。系统不会验证旧任务是否真的结束。
          </p>
          <p className="demo-muted">{run.reason ?? '旧任务处于 interrupted，尚未确认停止。'}</p>
          <label className="automations__check">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(event) => {
                setConfirmed(event.target.checked)
                setError(null)
              }}
            />
            <span>我已人工确认旧任务已停止，并愿意承担本次解除重叠的责任。</span>
          </label>
          <label className="cv-field">
            <span className="cv-field__label">核查说明（1~2000 字）</span>
            <textarea
              className="cv-textarea"
              rows={4}
              maxLength={MAX_NOTE}
              value={note}
              placeholder="写明你如何确认旧任务已停止，以及后续处理。"
              onChange={(event) => {
                setNote(event.target.value)
                setError(null)
              }}
            />
            <span className="cv-field__helper">
              已填写 <span className="cv-mono">{trimmed.length}</span> / <span className="cv-mono">{MAX_NOTE}</span> 字
            </span>
          </label>
          {error && <FieldError message={error} />}
        </div>
        <div className="cv-dialog__footer">
          <button className="cv-button cv-button--ghost" type="button" onClick={onClose}>
            取消
          </button>
          <button
            className="cv-button cv-button--primary"
            type="button"
            disabled={!valid || busy}
            onClick={() => void submit()}
          >
            {busy ? '提交中…' : '确认解除'}
          </button>
        </div>
      </div>
    </div>
  )
}

export function AutomationsView({ onOpenTask }: { onOpenTask: (taskId: string) => void }) {
  const [automations, setAutomations] = useState<Automation[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<AutomationDetail | null>(null)
  const [runs, setRuns] = useState<AutomationRun[]>([])
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [templates, setTemplates] = useState<InputTemplate[]>([])
  const [listError, setListError] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [runsError, setRunsError] = useState<string | null>(null)
  const [listLoading, setListLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [runsLoading, setRunsLoading] = useState(false)
  const [runsInitialLoading, setRunsInitialLoading] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [dialog, setDialog] = useState<DialogState | null>(null)
  const [resolveRun, setResolveRun] = useState<AutomationRun | null>(null)
  const [hidden, setHidden] = useState(document.hidden)
  const mounted = useRef(true)
  const controllers = useRef<Set<AbortController>>(new Set())
  const detailRound = useRef(0)
  const runsRound = useRef(0)

  const newSignal = useCallback(() => {
    const controller = new AbortController()
    controllers.current.add(controller)
    return {
      signal: controller.signal,
      release: () => controllers.current.delete(controller),
    }
  }, [])

  useEffect(() => {
    mounted.current = true
    const onVisibility = () => setHidden(document.hidden)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      mounted.current = false
      controllers.current.forEach((controller) => controller.abort())
      controllers.current.clear()
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  const refreshList = useCallback(async () => {
    const { signal, release } = newSignal()
    try {
      const list = await listAutomations(signal)
      if (!mounted.current || signal.aborted) return
      setAutomations(list)
      setListError(null)
      setListLoading(false)
    } catch (cause) {
      if (!mounted.current || signal.aborted || isAbort(cause)) return
      setListError(describeError(cause))
      setListLoading(false)
    } finally {
      release()
    }
  }, [newSignal])

  const loadDetail = useCallback(async (automationId: string) => {
    const round = ++detailRound.current
    const { signal, release } = newSignal()
    try {
      const data = await fetchAutomation(automationId, signal)
      if (!mounted.current || signal.aborted || round !== detailRound.current) return
      setDetail(data)
      setDetailError(null)
      setDetailLoading(false)
    } catch (cause) {
      if (!mounted.current || signal.aborted || isAbort(cause) || round !== detailRound.current) return
      setDetailError(describeError(cause))
      setDetailLoading(false)
    } finally {
      release()
    }
  }, [newSignal])

  const loadRuns = useCallback(async (automationId: string, cursor: string | null, append: boolean) => {
    const round = ++runsRound.current
    if (append) setRunsLoading(true)
    const { signal, release } = newSignal()
    try {
      const page = await listAutomationRuns(automationId, cursor, HISTORY_LIMIT, signal)
      if (!mounted.current || signal.aborted || round !== runsRound.current) return
      setRuns((previous) => {
        if (!append) return page.runs
        const seen = new Set(previous.map((item) => item.run_id))
        return [...previous, ...page.runs.filter((item) => !seen.has(item.run_id))]
      })
      setNextCursor(page.next_cursor)
      setRunsError(null)
      if (!append) setRunsInitialLoading(false)
    } catch (cause) {
      if (!mounted.current || signal.aborted || isAbort(cause) || round !== runsRound.current) return
      setRunsError(describeError(cause))
      if (!append) setRunsInitialLoading(false)
    } finally {
      if (mounted.current && round === runsRound.current && append) setRunsLoading(false)
      release()
    }
  }, [newSignal])

  useEffect(() => {
    void refreshList()
    void listAutomationTemplates()
      .then((data) => {
        if (mounted.current) setTemplates(data)
      })
      .catch(() => {
        if (mounted.current) setTemplates([])
      })
    if (hidden) return
    const timer = window.setInterval(() => void refreshList(), POLL_MS)
    return () => window.clearInterval(timer)
  }, [hidden, refreshList])

  useEffect(() => {
    if (!selectedId) return
    void loadDetail(selectedId)
    void loadRuns(selectedId, null, false)
    if (hidden) return
    const timer = window.setInterval(() => void loadDetail(selectedId), POLL_MS)
    return () => window.clearInterval(timer)
  }, [selectedId, hidden, loadDetail, loadRuns])

  const select = (automationId: string) => {
    detailRound.current += 1
    runsRound.current += 1
    setSelectedId(automationId)
    setDetail(null)
    setRuns([])
    setNextCursor(null)
    setDetailError(null)
    setRunsError(null)
    setDetailLoading(true)
    setRunsInitialLoading(true)
    setNotice(null)
  }

  const changeEnabled = async (automation: Automation, enabled: boolean) => {
    try {
      const updated = enabled
        ? await enableAutomation(automation.automation_id)
        : await disableAutomation(automation.automation_id)
      if (!mounted.current) return
      setAutomations((previous) =>
        previous.map((item) => (item.automation_id === updated.automation_id ? updated : item)),
      )
      setDetail((previous) =>
        previous && previous.automation_id === updated.automation_id ? { ...previous, ...updated } : previous,
      )
      setNotice({
        tone: 'info',
        text: enabled ? '已启用，后续按计划触发。' : '已停用，后续不再触发。',
      })
      void refreshList()
    } catch (cause) {
      if (!mounted.current) return
      setNotice({
        tone: 'error',
        text: `${enabled ? '启用' : '停用'}失败：${describeError(cause)}`,
        retry: () => void changeEnabled(automation, enabled),
      })
    }
  }

  const handleResolved = (updated: AutomationRun) => {
    const apply = (item: AutomationRun): AutomationRun =>
      item.run_id === updated.run_id || item.blocking_run_id === updated.run_id
        ? {
            ...item,
            overlap_resolved_at: updated.overlap_resolved_at,
            resolved_by: updated.resolved_by,
            resolution_note: updated.resolution_note,
          }
        : item
    setRuns((previous) => previous.map(apply))
    setDetail((previous) =>
      previous
        ? { ...previous, recent_runs: previous.recent_runs.map(apply) }
        : previous,
    )
    setResolveRun(null)
    setNotice({ tone: 'info', text: '已记录人工核查解除；系统没有自动证明旧任务已经停止。' })
  }

  return (
    <section className="automations" aria-label="自动化">
      <header className="automations__head">
        <div>
          <h1 className="automations__title">自动化</h1>
          <p className="automations__sub">定时/单次触发任务 · 错过最多补一次，上次未结束则跳过。</p>
        </div>
        <button
          className="cv-button cv-button--primary"
          type="button"
          onClick={() => setDialog({ mode: 'create' })}
        >
          新建自动化
        </button>
      </header>

      {notice && (
        <div
          className={`cv-alert automations__notice ${notice.tone === 'error' ? 'cv-alert--danger' : ''}`}
          role={notice.tone === 'error' ? 'alert' : 'status'}
        >
          <span>{notice.text}</span>
          <span className="automations__actions">
            {notice.retry && (
              <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={notice.retry}>
                重试
              </button>
            )}
            <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => setNotice(null)}>
              知道了
            </button>
          </span>
        </div>
      )}

      <div className="automations__grid">
        <aside className="automations__list cv-scrollbar-thin" aria-label="自动化列表">
          {listError && (
            <div className="automations__error" role="alert">
              <span>{listError} · 保留上次结果</span>
              <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => void refreshList()}>
                重试
              </button>
            </div>
          )}
          {listLoading && <p className="demo-muted">加载中…</p>}
          {automations.length === 0 && !listError && !listLoading && (
            <p className="demo-muted">还没有自动化，新建一条开始。</p>
          )}
          {automations.map((automation) => {
            const active = automation.automation_id === selectedId
            return (
              <button
                className={`automations__item ${active ? 'is-active' : ''}`}
                key={automation.automation_id}
                type="button"
                aria-current={active ? 'true' : undefined}
                onClick={() => select(automation.automation_id)}
              >
                <span className="automations__item-top">
                  <strong>{automation.name}</strong>
                  <StatusBadge
                    label={automation.enabled ? '已启用' : '已停用'}
                    tone={automation.enabled ? 'cv-status--success' : 'cv-status--info'}
                  />
                </span>
                <span className="automations__item-id cv-mono">{automation.automation_id}</span>
                <span className="automations__item-time cv-mono">
                  {automation.type === 'once' ? timeOf(automation.run_at) : automation.cron ?? '—'} · 下次{' '}
                  {timeOf(automation.next_run_at)}
                </span>
              </button>
            )
          })}
        </aside>

        <main className="automations__detail" aria-label="自动化详情">
          {!selectedId && <p className="demo-muted">从左侧选择一条自动化，查看配置、未来时间与触发历史。</p>}
          {selectedId && detailLoading && !detail && <p className="demo-muted">加载中…</p>}
          {detailError && (
            <div className="cv-alert cv-alert--danger automations__notice" role="alert">
              <span>{detailError} · 页面保留上次显示的内容</span>
              <button
                className="cv-button cv-button--sm cv-button--ghost"
                type="button"
                onClick={() => (selectedId ? void loadDetail(selectedId) : undefined)}
              >
                重试
              </button>
            </div>
          )}
          {detail && (
            <>
              <div className="automations__detail-head">
                <div>
                  <h2>{detail.name}</h2>
                  <StatusBadge
                    label={detail.enabled ? '已启用' : '已停用'}
                    tone={detail.enabled ? 'cv-status--success' : 'cv-status--info'}
                  />
                </div>
                <div className="automations__actions">
                  <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => setDialog({ mode: 'edit', automation: detail })}>
                    编辑
                  </button>
                  <button
                    className={`cv-button cv-button--sm ${detail.enabled ? 'cv-button--danger' : 'cv-button--secondary'}`}
                    type="button"
                    onClick={() => void changeEnabled(detail, !detail.enabled)}
                  >
                    {detail.enabled ? '停用' : '启用'}
                  </button>
                </div>
              </div>
              <div className="automations__meta">
                <span>标识：<span className="cv-mono">{detail.automation_id}</span></span>
                <span>修订：<span className="cv-mono">{detail.revision}</span></span>
                <span>类型：<span className="cv-mono">{detail.type}</span></span>
                <span>时区：<span className="cv-mono">{detail.timezone}</span></span>
                <span>下次：<span className="cv-mono">{timeOf(detail.next_run_at)}</span></span>
                <span>创建：<span className="cv-mono">{timeOf(detail.created_at)}</span></span>
                <span>更新：<span className="cv-mono">{timeOf(detail.updated_at)}</span></span>
              </div>
              <p className="cv-alert" role="status">错过最多补一次，上次未结束则跳过。</p>
              <p className="cv-alert" role="status">
                编辑配置或停用自动化不会取消或修改已经创建的 Task，只影响后续触发。
              </p>

              <section className="automations__section">
                <h3>配置</h3>
                <p className="automations__goal">{detail.goal}</p>
                {detail.acceptance_criteria.length > 0 ? (
                  <ol className="automations__criteria">
                    {detail.acceptance_criteria.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
                  </ol>
                ) : (
                  <p className="demo-muted">未提供验收要求。</p>
                )}
                <div className="automations__meta">
                  <span>
                    输入模板：
                    {detail.input_template_id ? (
                      <span className="cv-mono">{detail.input_template_id}</span>
                    ) : (
                      '不使用'
                    )}
                  </span>
                  <span>
                    计划：
                    {detail.type === 'once' ? (
                      <span className="cv-mono">{timeOf(detail.run_at)}</span>
                    ) : (
                      <span className="cv-mono">{detail.cron ?? '—'}</span>
                    )}
                  </span>
                </div>
              </section>

              <section className="automations__section">
                <h3>未来时间</h3>
                <SchedulePreview points={detail.upcoming.slice(0, 3)} timezone={detail.timezone} />
              </section>

              <section className="automations__section">
                <h3>最近触发历史</h3>
                {runsInitialLoading && <p className="demo-muted">加载中…</p>}
                {runs.length === 0 && !runsError && !runsInitialLoading ? (
                  <p className="demo-muted">还没有触发记录。</p>
                ) : null}
                {runs.length > 0 && (
                  <div className="cv-table-wrap automations__history cv-scrollbar-thin">
                    <table className="cv-table">
                      <thead>
                        <tr>
                          <th>计划时间</th>
                          <th>实际触发</th>
                          <th>结果</th>
                          <th>任务</th>
                          <th>说明</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {runs.map((run) => (
                          <tr key={run.run_id}>
                            <td className="cv-mono">{timeOf(run.scheduled_at)}</td>
                            <td className="cv-mono">{timeOf(run.fired_at)}</td>
                            <td>
                              <StatusBadge
                                label={run.result === 'created' ? '已创建 Task' : '已跳过'}
                                tone={run.result === 'created' ? 'cv-status--success' : 'cv-status--warning'}
                              />
                              {run.task_status && (
                                <div className="cv-field__helper">
                                  任务状态 <span className="cv-mono">{run.task_status}</span>
                                </div>
                              )}
                            </td>
                            <td className="cv-mono">{run.task_id ?? '—'}</td>
                            <td>
                              {run.result === 'skipped' ? run.reason ?? '未提供原因' : '按快照创建 Task'}
                              {run.overlap_resolved_at && (
                                <div className="automations__resolved">
                                  已人工解除 <span className="cv-mono">{timeOf(run.overlap_resolved_at)}</span>
                                  {run.resolution_note ? ` · ${run.resolution_note}` : ''}
                                </div>
                              )}
                            </td>
                            <td>
                              <div className="automations__actions">
                                {run.result === 'created' && run.task_id && (
                                  <button
                                    className="cv-button cv-button--sm cv-button--ghost"
                                    type="button"
                                    onClick={() => onOpenTask(run.task_id as string)}
                                  >
                                    打开任务
                                  </button>
                                )}
                                {needsResolution(run) && !run.overlap_resolved_at && (
                                  <button
                                    className="cv-button cv-button--sm cv-button--secondary"
                                    type="button"
                                    onClick={() => setResolveRun(run)}
                                  >
                                    核查解除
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
                {runsError && (
                  <div className="automations__error" role="alert">
                    <span>{runsError} · 保留上次结果</span>
                    <button
                      className="cv-button cv-button--sm cv-button--ghost"
                      type="button"
                      onClick={() => (selectedId ? void loadRuns(selectedId, null, false) : undefined)}
                    >
                      重试
                    </button>
                  </div>
                )}
                <div className="automations__pager">
                  <span className="cv-field__helper">已显示 <span className="cv-mono">{runs.length}</span> 条</span>
                  {nextCursor ? (
                    <button
                      className="cv-button cv-button--sm cv-button--ghost"
                      type="button"
                      disabled={runsLoading}
                      onClick={() => {
                        if (selectedId && nextCursor && !runsLoading) void loadRuns(selectedId, nextCursor, true)
                      }}
                    >
                      {runsLoading ? '加载中…' : '加载更多'}
                    </button>
                  ) : null}
                </div>
              </section>
            </>
          )}
        </main>
      </div>

      {dialog && (
        <AutomationDialog
          key={dialog.mode === 'edit' ? dialog.automation.automation_id : 'create'}
          automation={dialog.mode === 'edit' ? dialog.automation : null}
          templates={templates}
          onClose={() => setDialog(null)}
          onSaved={(saved) => {
            setDialog(null)
            setNotice({ tone: 'info', text: '已保存自动化配置。' })
            select(saved.automation_id)
            void refreshList()
          }}
        />
      )}
      {resolveRun && selectedId && (
        <ResolveDialog
          automationId={selectedId}
          run={resolveRun}
          targetRunId={resolveRun.blocking_run_id ?? resolveRun.run_id}
          onClose={() => setResolveRun(null)}
          onResolved={handleResolved}
        />
      )}
    </section>
  )
}
