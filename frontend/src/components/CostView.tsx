import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import type { AuthIdentity } from '../api/auth.ts'
import {
  createCandidate,
  createPrice,
  describeError,
  disableCandidate,
  enableCandidate,
  fetchAudit,
  fetchMyQuota,
  fetchUsage,
  listCandidates,
  listPrices,
  listQuotas,
  listReservations,
  listRules,
  patchCandidate,
  patchQuota,
  patchRule,
  reconcileReservation,
  type CostAuditEvent,
  type CostAuditFilters,
  type CostCandidate,
  type CostQuota,
  type CostReservation,
  type CostRule,
  type CostUsageFilters,
  type CostUsageResult,
  type ReconcileAction,
} from '../api/cost.ts'

type AdminTab = 'candidates' | 'prices' | 'quotas' | 'reservations' | 'usage' | 'audit'

const TABS: { key: AdminTab; label: string }[] = [
  { key: 'candidates', label: '候选与规则' },
  { key: 'prices', label: '价格' },
  { key: 'quotas', label: '员工配额' },
  { key: 'reservations', label: '异常核对' },
  { key: 'usage', label: '用量汇总' },
  { key: 'audit', label: '操作审计' },
]

const PAGE_SIZE = 20

function numberText(value: number | null | undefined): string {
  return value === null || value === undefined || Number.isNaN(value) ? '未知' : String(value)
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

function parseNumber(value: string): number | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

function detailText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return '无法展示的详情'
    }
  }
  return value === null || value === undefined ? '—' : String(value)
}

function statusTone(status: string | null | undefined): string {
  const value = String(status ?? '').toLowerCase()
  if (value === 'enabled' || value === 'settled' || value === 'success' || value === 'active') {
    return 'cv-status--success'
  }
  if (value === 'unknown' || value === 'partial' || value === 'reserved' || value === 'conflict') {
    return 'cv-status--warning'
  }
  if (value === 'disabled' || value === 'failed' || value === 'released' || value === 'overage') {
    return 'cv-status--danger'
  }
  return 'cv-status--info'
}

function Pager({
  page,
  total,
  onChange,
}: {
  page: number
  total: number
  onChange: (page: number) => void
}) {
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  return (
    <div className="cost__pager">
      <button
        className="cv-button cv-button--ghost cv-button--sm"
        type="button"
        disabled={page <= 1}
        onClick={() => onChange(page - 1)}
      >
        上一页
      </button>
      <span className="cv-mono">
        {page} / {pages} · {total} 条
      </span>
      <button
        className="cv-button cv-button--ghost cv-button--sm"
        type="button"
        disabled={page >= pages}
        onClick={() => onChange(page + 1)}
      >
        下一页
      </button>
    </div>
  )
}

function CandidatesPanel() {
  const [candidates, setCandidates] = useState<CostCandidate[]>([])
  const [rules, setRules] = useState<CostRule[]>([])
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form, setForm] = useState({
    cli_id: '',
    model_id: '',
    tier: '',
    task_types: '',
    priority: '0',
    supports_model_pin: false,
    data_scope: '',
  })
  const [ruleTaskType, setRuleTaskType] = useState('')
  const [ruleJson, setRuleJson] = useState('')

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    try {
      const [nextCandidates, nextRules] = await Promise.all([
        listCandidates(signal),
        listRules(signal),
      ])
      setCandidates(nextCandidates)
      setRules(nextRules)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const run = async (action: () => Promise<unknown>, success: string) => {
    setSaving(true)
    setNotice(null)
    try {
      await action()
      setNotice(success)
      await load()
    } catch (caught) {
      setNotice(describeError(caught))
    } finally {
      setSaving(false)
    }
  }

  const submitCandidate = (event: FormEvent) => {
    event.preventDefault()
    void run(
      () =>
        createCandidate({
          cli_id: form.cli_id.trim(),
          model_id: form.model_id.trim(),
          tier: form.tier.trim(),
          task_types: form.task_types
            .split(/[\n,，]/)
            .map((item) => item.trim())
            .filter(Boolean),
          priority: Number(form.priority) || 0,
          supports_model_pin: form.supports_model_pin,
          data_scope: form.data_scope.trim(),
        }),
      '候选已创建，启用后才会参与路由。',
    ).then(() =>
      setForm({
        cli_id: '',
        model_id: '',
        tier: '',
        task_types: '',
        priority: '0',
        supports_model_pin: false,
        data_scope: '',
      }),
    )
  }

  const toggleCandidate = (candidate: CostCandidate) => {
    const action = candidate.enabled ? disableCandidate : enableCandidate
    void run(() => action(candidate.candidate_id), candidate.enabled ? '候选已停用。' : '候选已启用。')
  }

  const editCandidate = (candidate: CostCandidate) => {
    void run(
      () =>
        patchCandidate(candidate.candidate_id, {
          tier: candidate.tier,
          priority: candidate.priority,
          supports_model_pin: candidate.supports_model_pin,
          data_scope: candidate.data_scope,
          task_types: candidate.task_types,
        }),
      `候选 ${candidate.candidate_id} 已按当前服务端状态提交更新。`,
    )
  }

  const submitRule = (event: FormEvent) => {
    event.preventDefault()
    let payload: Record<string, unknown>
    try {
      const parsed: unknown = JSON.parse(ruleJson)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('规则必须是 JSON 对象')
      }
      payload = parsed as Record<string, unknown>
    } catch {
      setNotice('规则内容必须是有效的 JSON 对象。')
      return
    }
    void run(() => patchRule(ruleTaskType.trim(), payload), '规则已保存。')
  }

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">候选与规则</h2>
          <p className="cost__hint">展示 CLI、模型、档位、排序、状态与兼容检查结果；启用与规则由服务端校验。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>
          刷新
        </button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      <form className="cost-form" onSubmit={submitCandidate}>
        <h3 className="cost__section-title">新增候选</h3>
        <div className="cost__form-grid">
          <label className="cv-field"><span className="cv-field__label">CLI ID</span><input className="cv-input cv-mono" value={form.cli_id} onChange={(event) => setForm({ ...form, cli_id: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">模型 ID</span><input className="cv-input cv-mono" value={form.model_id} onChange={(event) => setForm({ ...form, model_id: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">档位</span><input className="cv-input" value={form.tier} onChange={(event) => setForm({ ...form, tier: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">优先级</span><input className="cv-input cv-mono" type="number" value={form.priority} onChange={(event) => setForm({ ...form, priority: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">任务类型（逗号或换行分隔）</span><input className="cv-input" value={form.task_types} onChange={(event) => setForm({ ...form, task_types: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">数据范围</span><input className="cv-input" value={form.data_scope} onChange={(event) => setForm({ ...form, data_scope: event.target.value })} /></label>
          <div className="cv-field">
            <span className="cv-field__label">支持模型固定</span>
            <div className="cv-segmented" role="group" aria-label="支持模型固定">
              {[false, true].map((value) => (
                <button
                  key={String(value)}
                  className={`cv-segmented__item ${form.supports_model_pin === value ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.supports_model_pin === value}
                  onClick={() => setForm({ ...form, supports_model_pin: value })}
                >
                  {value ? '支持' : '不支持'}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="cost__actions">
          <button className="cv-button cv-button--primary" type="submit" disabled={saving}>添加候选</button>
        </div>
      </form>

      {loading ? (
        <p className="cost__hint">正在加载候选与规则…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
          <table className="cv-table cost__table">
            <thead><tr><th>候选</th><th>档位 / 排序</th><th>任务类型</th><th>数据范围</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>
              {candidates.map((candidate) => (
                <tr key={candidate.candidate_id}>
                  <td>
                    <div className="cost__primary">{candidate.cli_id} / {candidate.model_id}</div>
                    <div className="cost__meta cv-mono">{candidate.candidate_id}</div>
                    <div className="cost__meta">{detailText(candidate.compatibility)}</div>
                  </td>
                  <td><span className="cv-mono">{candidate.tier}</span><div className="cost__meta cv-mono">优先级 {candidate.priority}</div></td>
                  <td className="cv-mono">{(candidate.task_types ?? []).join('、') || '—'}</td>
                  <td>{candidate.data_scope || '—'}<div className="cost__meta">{candidate.supports_model_pin ? '支持模型固定' : '不支持模型固定'}</div></td>
                  <td>
                    <span className={`cv-status ${candidate.enabled ? 'cv-status--success' : 'cv-status--danger'}`}>
                      <span className="cv-status__dot" />
                      {candidate.enabled ? '已启用' : '已停用'}
                    </span>
                  </td>
                  <td>
                    <div className="cv-table__actions">
                      <button className="cv-button cv-button--secondary cv-button--sm" type="button" disabled={saving} onClick={() => toggleCandidate(candidate)}>{candidate.enabled ? '停用' : '启用'}</button>
                      <button className="cv-button cv-button--ghost cv-button--sm" type="button" disabled={saving} onClick={() => editCandidate(candidate)}>保存当前配置</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {candidates.length === 0 && <p className="cost__empty">没有后端返回的候选。</p>}
        </div>
      )}

      <section className="cost__section">
        <h3 className="cost__section-title">路由规则</h3>
        {rules.length === 0 ? (
          <p className="cost__hint">没有后端返回的规则。</p>
        ) : (
          <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
            <table className="cv-table cost__table">
              <thead><tr><th>任务类型</th><th>候选顺序</th><th>策略</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                {rules.map((rule) => (
                  <tr key={rule.task_type}>
                    <td className="cv-mono">{rule.task_type}</td>
                    <td className="cv-mono">{(rule.candidate_ids ?? []).join('、') || '—'}</td>
                    <td>{rule.strategy || '由后端决定'}</td>
                    <td>
                      <span className={`cv-status ${rule.enabled === false ? 'cv-status--danger' : 'cv-status--success'}`}>
                        <span className="cv-status__dot" />
                        {rule.enabled === false ? '已停用' : '生效中'}
                      </span>
                    </td>
                    <td>
                      <button className="cv-button cv-button--ghost cv-button--sm" type="button" onClick={() => { setRuleTaskType(rule.task_type); setRuleJson(JSON.stringify(rule, null, 2)); setNotice(null) }}>编辑</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {ruleTaskType && (
          <form className="cost-form" onSubmit={submitRule}>
            <h3 className="cost__section-title">编辑规则 {ruleTaskType}</h3>
            <label className="cv-field">
              <span className="cv-field__label">规则 JSON（仅提交脱敏配置字段）</span>
              <textarea className="cv-textarea cost__json" rows={6} value={ruleJson} onChange={(event) => setRuleJson(event.target.value)} required />
            </label>
            <div className="cost__actions">
              <button className="cv-button cv-button--secondary" type="button" onClick={() => setRuleTaskType('')}>取消</button>
              <button className="cv-button cv-button--primary" type="submit" disabled={saving}>保存规则</button>
            </div>
          </form>
        )}
      </section>
    </section>
  )
}

function PricesPanel() {
  const [prices, setPrices] = useState<CostPriceImport[]>([])
  const [candidateFilter, setCandidateFilter] = useState('')
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form, setForm] = useState({
    candidate_id: '',
    currency: 'CNY',
    input_price: '',
    output_price: '',
    cache_price: '',
    unit: '1M tokens',
    effective_at: '',
    source: '',
  })

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setNotice(null)
    try {
      setPrices(await listPrices(candidateFilter.trim() || undefined, signal))
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [candidateFilter])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setNotice(null)
    void createPrice({
      candidate_id: form.candidate_id.trim(),
      currency: form.currency.trim(),
      input_price: parseNumber(form.input_price),
      output_price: parseNumber(form.output_price),
      cache_price: parseNumber(form.cache_price),
      unit: form.unit.trim(),
      effective_at: form.effective_at,
      source: form.source.trim(),
    })
      .then(() => {
        setNotice('价格版本已保存。')
        void load()
      })
      .catch((caught) => setNotice(describeError(caught)))
      .finally(() => setSaving(false))
  }

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">价格</h2>
          <p className="cost__hint">展示币种、计价单位、生效日期与来源；空价格保持未知，不按零处理。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>刷新</button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      <form className="cost-form" onSubmit={submit}>
        <h3 className="cost__section-title">新增价格版本</h3>
        <div className="cost__form-grid">
          <label className="cv-field"><span className="cv-field__label">候选 ID</span><input className="cv-input cv-mono" value={form.candidate_id} onChange={(event) => setForm({ ...form, candidate_id: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">币种</span><input className="cv-input" value={form.currency} onChange={(event) => setForm({ ...form, currency: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">输入单价</span><input className="cv-input cv-mono" type="number" step="any" value={form.input_price} onChange={(event) => setForm({ ...form, input_price: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">输出单价</span><input className="cv-input cv-mono" type="number" step="any" value={form.output_price} onChange={(event) => setForm({ ...form, output_price: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">缓存单价</span><input className="cv-input cv-mono" type="number" step="any" value={form.cache_price} onChange={(event) => setForm({ ...form, cache_price: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">计价单位</span><input className="cv-input" value={form.unit} onChange={(event) => setForm({ ...form, unit: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">生效日期</span><input className="cv-input cv-mono" type="date" value={form.effective_at} onChange={(event) => setForm({ ...form, effective_at: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">来源</span><input className="cv-input" value={form.source} onChange={(event) => setForm({ ...form, source: event.target.value })} required /></label>
        </div>
        <div className="cost__actions">
          <button className="cv-button cv-button--primary" type="submit" disabled={saving}>保存价格</button>
        </div>
      </form>

      <div className="cost__filters">
        <label className="cv-field"><span className="cv-field__label">按候选筛选</span><input className="cv-input cv-mono" value={candidateFilter} onChange={(event) => setCandidateFilter(event.target.value)} placeholder="candidate-id" /></label>
        <button className="cv-button cv-button--secondary" type="button" onClick={() => void load()}>查询</button>
      </div>

      {loading ? (
        <p className="cost__hint">正在加载价格…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
          <table className="cv-table cost__table">
            <thead><tr><th>价格</th><th>候选</th><th>输入 / 输出 / 缓存</th><th>单位</th><th>生效 / 版本</th><th>来源</th></tr></thead>
            <tbody>
              {prices.map((price) => (
                <tr key={price.price_id}>
                  <td className="cv-mono">{price.price_id}</td>
                  <td className="cv-mono">{price.candidate_id}</td>
                  <td className="cv-mono">{numberText(price.input_price)} / {numberText(price.output_price)} / {numberText(price.cache_price)}</td>
                  <td>{price.unit}<div className="cost__meta">{price.currency}</div></td>
                  <td><span className="cv-mono">{timeOf(price.effective_at)}</span><div className="cost__meta cv-mono">v{price.version}</div></td>
                  <td>{price.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {prices.length === 0 && <p className="cost__empty">没有后端返回的价格版本。</p>}
        </div>
      )}
    </section>
  )
}

// Alias keeps the component above readable while retaining the API client type.
type CostPriceImport = import('../api/cost.ts').CostPrice

function QuotasPanel() {
  const [quotas, setQuotas] = useState<CostQuota[]>([])
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [form, setForm] = useState({ user_id: '', monthly_limit: '', unlimited: false })

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    try {
      setQuotas(await listQuotas(signal))
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setSaving(true)
    setNotice(null)
    void patchQuota(form.user_id.trim(), {
      unlimited: form.unlimited,
      monthly_limit: form.unlimited ? null : parseNumber(form.monthly_limit),
    })
      .then(() => {
        setNotice('配额已保存；0 表示无额度，不代表无限。')
        void load()
      })
      .catch((caught) => setNotice(describeError(caught)))
      .finally(() => setSaving(false))
  }

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">员工配额</h2>
          <p className="cost__hint">显式区分 unlimited 与有限额度；预留是教学初值不是硬上限。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>刷新</button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      <form className="cost-form" onSubmit={submit}>
        <h3 className="cost__section-title">设置员工账期</h3>
        <div className="cost__form-grid">
          <label className="cv-field"><span className="cv-field__label">用户 ID</span><input className="cv-input cv-mono" value={form.user_id} onChange={(event) => setForm({ ...form, user_id: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">月额度</span><input className="cv-input cv-mono" type="number" min={0} value={form.monthly_limit} onChange={(event) => setForm({ ...form, monthly_limit: event.target.value })} disabled={form.unlimited} /></label>
          <div className="cv-field">
            <span className="cv-field__label">额度类型</span>
            <div className="cv-segmented" role="group" aria-label="额度类型">
              {[false, true].map((value) => (
                <button
                  key={String(value)}
                  className={`cv-segmented__item ${form.unlimited === value ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.unlimited === value}
                  onClick={() => setForm({ ...form, unlimited: value })}
                >
                  {value ? '不限额' : '有限额度'}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="cost__actions">
          <button className="cv-button cv-button--primary" type="submit" disabled={saving || !form.user_id.trim()}>保存配额</button>
        </div>
      </form>

      {loading ? (
        <p className="cost__hint">正在加载配额…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
          <table className="cv-table cost__table">
            <thead><tr><th>员工</th><th>账期</th><th>月额度</th><th>已结算</th><th>预留</th><th>状态</th></tr></thead>
            <tbody>
              {quotas.map((quota) => {
                const unknown = quota.settled_tokens === null || quota.reserved_tokens === null
                return (
                  <tr key={quota.user_id}>
                    <td className="cv-mono">{quota.user_id}</td>
                    <td className="cv-mono">{timeOf(quota.period_start)} — {timeOf(quota.period_end)}<div className="cost__meta">{quota.timezone}</div></td>
                    <td className="cv-mono">{quota.unlimited ? '不限额' : numberText(quota.monthly_limit)}</td>
                    <td className="cv-mono">{numberText(quota.settled_tokens)}</td>
                    <td className="cv-mono">{numberText(quota.reserved_tokens)}</td>
                    <td>
                      <div className="cost__chips">
                        <span className={`cv-status ${quota.overage ? 'cv-status--danger' : 'cv-status--success'}`}><span className="cv-status__dot" />{quota.overage ? '超额' : '正常'}</span>
                        {unknown && <span className={`cv-status cv-status--warning`}><span className="cv-status__dot" />未知</span>}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {quotas.length === 0 && <p className="cost__empty">没有后端返回的配额。</p>}
        </div>
      )}
    </section>
  )
}

function ReservationsPanel() {
  const [reservations, setReservations] = useState<CostReservation[]>([])
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [result, setResult] = useState<{ before: string; after: string } | null>(null)
  const [form, setForm] = useState({
    reservation_id: '',
    action: 'settle' as ReconcileAction,
    settled_tokens: '',
    reason: '',
    reservation_version: '',
    request_id: '',
  })

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    try {
      setReservations(await listReservations(signal))
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const before = reservations.find((item) => item.reservation_id === form.reservation_id.trim())
    setSaving(true)
    setNotice(null)
    setResult(null)
    void reconcileReservation(form.reservation_id.trim(), {
      action: form.action,
      reason: form.reason.trim(),
      settled_tokens: parseNumber(form.settled_tokens),
      reservation_version: parseNumber(form.reservation_version) ?? undefined,
      request_id: form.request_id.trim() || undefined,
    })
      .then((updated) => {
        setResult({
          before: before?.status ?? '未取得处理前状态',
          after: `${updated.status} · 结算 ${numberText(updated.settled_tokens)}`,
        })
        setNotice('核对结果已提交；重复请求会返回同一结果。')
        void load()
      })
      .catch((caught) => setNotice(describeError(caught)))
      .finally(() => setSaving(false))
  }

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">异常核对</h2>
          <p className="cost__hint">处理前状态、处理方式与依据都会进入审计；未知不等于零，释放必须有无调用证据。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>刷新</button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}
      {result && (
        <div className="cost__notice-card" role="status">
          <span>处理前：<span className="cv-mono">{result.before}</span></span>
          <span>处理后：<span className="cv-mono">{result.after}</span></span>
        </div>
      )}

      <form className="cost-form" onSubmit={submit}>
        <h3 className="cost__section-title">提交核对</h3>
        <div className="cost__form-grid">
          <label className="cv-field"><span className="cv-field__label">预留 ID</span><input className="cv-input cv-mono" value={form.reservation_id} onChange={(event) => setForm({ ...form, reservation_id: event.target.value })} required /></label>
          <label className="cv-field"><span className="cv-field__label">最终结算 Token（未知可留空）</span><input className="cv-input cv-mono" type="number" min={0} value={form.settled_tokens} onChange={(event) => setForm({ ...form, settled_tokens: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">版本</span><input className="cv-input cv-mono" type="number" value={form.reservation_version} onChange={(event) => setForm({ ...form, reservation_version: event.target.value })} /></label>
          <label className="cv-field"><span className="cv-field__label">幂等请求 ID</span><input className="cv-input cv-mono" value={form.request_id} onChange={(event) => setForm({ ...form, request_id: event.target.value })} /></label>
          <label className="cv-field cost__field-wide"><span className="cv-field__label">依据摘要</span><textarea className="cv-textarea" rows={3} value={form.reason} onChange={(event) => setForm({ ...form, reason: event.target.value })} required /></label>
          <div className="cv-field cost__field-wide">
            <span className="cv-field__label">处理方式</span>
            <div className="cv-segmented" role="group" aria-label="处理方式">
              {([
                { value: 'settle', label: '按最终用量结算' },
                { value: 'release', label: '确认无调用释放' },
                { value: 'unknown', label: '标记未知' },
                { value: 'conflict', label: '标记冲突' },
              ] as const).map((item) => (
                <button
                  key={item.value}
                  className={`cv-segmented__item ${form.action === item.value ? 'cv-segmented__item--active' : ''}`}
                  type="button"
                  aria-pressed={form.action === item.value}
                  onClick={() => setForm({ ...form, action: item.value })}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="cost__actions">
          <button className="cv-button cv-button--primary" type="submit" disabled={saving || !form.reservation_id.trim()}>提交核对</button>
        </div>
      </form>

      {loading ? (
        <p className="cost__hint">正在加载预留…</p>
      ) : (
        <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
          <table className="cv-table cost__table">
            <thead><tr><th>预留</th><th>运行</th><th>用户</th><th>预留 / 结算</th><th>状态</th><th>原因</th></tr></thead>
            <tbody>
              {reservations.map((reservation) => (
                <tr key={reservation.reservation_id}>
                  <td className="cv-mono">{reservation.reservation_id}</td>
                  <td><div className="cv-mono">{reservation.platform_run_id}</div><div className="cost__meta">{reservation.run_kind}</div></td>
                  <td className="cv-mono">{reservation.user_id}</td>
                  <td className="cv-mono">{numberText(reservation.reserved_tokens)} / {numberText(reservation.settled_tokens)}</td>
                  <td><span className={`cv-status ${statusTone(reservation.status)}`}><span className="cv-status__dot" />{reservation.status}</span></td>
                  <td>{reservation.reason || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {reservations.length === 0 && <p className="cost__empty">没有后端返回的预留。</p>}
        </div>
      )}
    </section>
  )
}

function UsagePanel({ ownOnly, currentUserId }: { ownOnly: boolean; currentUserId: string }) {
  const [filters, setFilters] = useState<CostUsageFilters>({
    user_id: ownOnly ? currentUserId : '',
    project_id: '',
    agent_id: '',
    model: '',
    from: '',
    to: '',
  })
  const [result, setResult] = useState<CostUsageResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [page, setPage] = useState(1)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setNotice(null)
    try {
      setResult(await fetchUsage(filters, signal))
      setPage(1)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [filters])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const rows = useMemo(() => result?.usage ?? [], [result])
  const visible = rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">{ownOnly ? '我的用量' : '用量汇总'}</h2>
          <p className="cost__hint">已知值与未知条数分别展示；不同币种不相加，null 不当作零。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>刷新</button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      <form className="cost__filters" onSubmit={(event) => { event.preventDefault(); void load() }}>
        {!ownOnly && (
          <label className="cv-field"><span className="cv-field__label">用户 ID</span><input className="cv-input cv-mono" value={filters.user_id ?? ''} onChange={(event) => setFilters({ ...filters, user_id: event.target.value })} /></label>
        )}
        <label className="cv-field"><span className="cv-field__label">项目 ID</span><input className="cv-input cv-mono" value={filters.project_id ?? ''} onChange={(event) => setFilters({ ...filters, project_id: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">Agent ID</span><input className="cv-input cv-mono" value={filters.agent_id ?? ''} onChange={(event) => setFilters({ ...filters, agent_id: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">模型</span><input className="cv-input cv-mono" value={filters.model ?? ''} onChange={(event) => setFilters({ ...filters, model: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">开始</span><input className="cv-input cv-mono" type="date" value={filters.from ?? ''} onChange={(event) => setFilters({ ...filters, from: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">结束</span><input className="cv-input cv-mono" type="date" value={filters.to ?? ''} onChange={(event) => setFilters({ ...filters, to: event.target.value })} /></label>
        <button className="cv-button cv-button--secondary" type="submit">查询</button>
      </form>

      {result && (
        <div className="cost__notice-card">
          <span>已知小计：<span className="cv-mono">{numberText(result.known_total)}</span></span>
          <span>币种：<span className="cv-mono">{(result.currencies ?? []).join('、') || '—'}</span></span>
          <span>未知条数：<span className="cv-mono">{numberText(result.unknown_count)}</span></span>
          <span className={`cv-status ${result.partial || (result.unknown_count ?? 0) > 0 ? 'cv-status--warning' : 'cv-status--success'}`}><span className="cv-status__dot" />{result.partial || (result.unknown_count ?? 0) > 0 ? '部分未知' : '数据完整'}</span>
        </div>
      )}

      {loading ? (
        <p className="cost__hint">正在加载用量…</p>
      ) : (
        <>
          <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
            <table className="cv-table cost__table">
              <thead><tr><th>关联</th><th>模型</th><th>Token</th><th>费用</th><th>标识</th><th>原因</th></tr></thead>
              <tbody>
                {visible.map((row, index) => (
                  <tr key={String(row.usage_id ?? `${row.user_id ?? ''}-${index}`)}>
                    <td>
                      <div className="cv-mono">{row.user_id || '—'}</div>
                      <div className="cost__meta cv-mono">{row.project_id || row.agent_id || '—'}</div>
                    </td>
                    <td className="cv-mono">{row.model || '—'}</td>
                    <td className="cv-mono">{numberText(row.total_tokens)}<div className="cost__meta">入 {numberText(row.input_tokens)} / 出 {numberText(row.output_tokens)}</div></td>
                    <td className="cv-mono">{numberText(row.cost)}<div className="cost__meta">{row.currency || row.cost_source || '—'}</div></td>
                    <td>
                      <div className="cost__chips">
                        {row.unknown && <span className="cv-status cv-status--warning"><span className="cv-status__dot" />未知</span>}
                        {row.mock && <span className="cv-status cv-status--info"><span className="cv-status__dot" />Mock</span>}
                        {row.partial && <span className="cv-status cv-status--warning"><span className="cv-status__dot" />部分</span>}
                        {!row.unknown && !row.mock && !row.partial && <span className="cv-status cv-status--success"><span className="cv-status__dot" />已知</span>}
                      </div>
                    </td>
                    <td>{row.reason || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {rows.length === 0 && <p className="cost__empty">没有后端返回的用量记录。</p>}
          </div>
          <Pager page={page} total={rows.length} onChange={setPage} />
        </>
      )}
    </section>
  )
}

function AuditPanel() {
  const [events, setEvents] = useState<CostAuditEvent[]>([])
  const [filters, setFilters] = useState<CostAuditFilters>({ action: '', actor: '', from: '', to: '' })
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [page, setPage] = useState(1)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setNotice(null)
    try {
      setEvents(await fetchAudit(filters, signal))
      setPage(1)
    } catch (caught) {
      if (caught instanceof DOMException && caught.name === 'AbortError') return
      setNotice(describeError(caught))
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [filters])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  const visible = events.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)

  return (
    <section className="cost__panel">
      <header className="cost__panel-head">
        <div>
          <h2 className="cost__section-title">操作审计</h2>
          <p className="cost__hint">只展示脱敏详情与关联 ID；审计只读，不提供编辑或删除。</p>
        </div>
        <button className="cv-button cv-button--secondary cv-button--sm" type="button" onClick={() => void load()}>刷新</button>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}

      <form className="cost__filters" onSubmit={(event) => { event.preventDefault(); void load() }}>
        <label className="cv-field"><span className="cv-field__label">动作</span><input className="cv-input cv-mono" value={filters.action ?? ''} onChange={(event) => setFilters({ ...filters, action: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">操作者</span><input className="cv-input cv-mono" value={filters.actor ?? ''} onChange={(event) => setFilters({ ...filters, actor: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">开始</span><input className="cv-input cv-mono" type="date" value={filters.from ?? ''} onChange={(event) => setFilters({ ...filters, from: event.target.value })} /></label>
        <label className="cv-field"><span className="cv-field__label">结束</span><input className="cv-input cv-mono" type="date" value={filters.to ?? ''} onChange={(event) => setFilters({ ...filters, to: event.target.value })} /></label>
        <button className="cv-button cv-button--secondary" type="submit">查询</button>
      </form>

      {loading ? (
        <p className="cost__hint">正在加载审计…</p>
      ) : (
        <>
          <div className="cv-table-wrap cv-scrollbar-thin cost__table-wrap">
            <table className="cv-table cost__table">
              <thead><tr><th>事件</th><th>操作者 / 动作</th><th>对象</th><th>结果</th><th>脱敏详情</th><th>时间 / 请求</th></tr></thead>
              <tbody>
                {visible.map((event) => (
                  <tr key={event.event_id}>
                    <td className="cv-mono">{event.event_id}</td>
                    <td><div className="cv-mono">{event.actor}</div><div className="cost__meta cv-mono">{event.action}</div></td>
                    <td><div>{event.object_type}</div><div className="cost__meta cv-mono">{event.object_id}</div></td>
                    <td><span className={`cv-status ${statusTone(event.result)}`}><span className="cv-status__dot" />{event.result}</span></td>
                    <td className="cost__long">{detailText(event.detail)}</td>
                    <td className="cv-mono">{timeOf(event.created_at)}<div className="cost__meta">{event.request_id || '—'}</div></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {events.length === 0 && <p className="cost__empty">没有后端返回的审计事件。</p>}
          </div>
          <Pager page={page} total={events.length} onChange={setPage} />
        </>
      )}
    </section>
  )
}

function EmployeeCost({ identity }: { identity: AuthIdentity }) {
  const [quota, setQuota] = useState<CostQuota | null>(null)
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    fetchMyQuota(controller.signal)
      .then(setQuota)
      .catch((caught) => setNotice(describeError(caught)))
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [])

  const unknown = quota === null || quota.settled_tokens === null || quota.reserved_tokens === null

  return (
    <section className="cost" aria-label="我的成本">
      <header className="cost__head">
        <div>
          <h1 className="cost__title">我的额度与用量</h1>
          <p className="cost__sub">已结算、预留与未知分别展示；预留是教学初值不是硬上限。</p>
        </div>
      </header>
      {notice && <div className="cv-alert cv-alert--multiline" role="status">{notice}</div>}
      <div className="cost__quota-card">
        <div><span>用户</span><span className="cv-mono">{identity.user_id}</span></div>
        <div><span>账期</span><span className="cv-mono">{quota ? `${timeOf(quota.period_start)} — ${timeOf(quota.period_end)}` : '—'}</span></div>
        <div><span>月额度</span><span className="cv-mono">{quota ? (quota.unlimited ? '不限额' : numberText(quota.monthly_limit)) : '—'}</span></div>
        <div><span>已结算</span><span className="cv-mono">{numberText(quota?.settled_tokens)}</span></div>
        <div><span>预留</span><span className="cv-mono">{numberText(quota?.reserved_tokens)}</span></div>
        <div>
          <span>状态</span>
          <span className="cost__chips">
            <span className={`cv-status ${quota?.overage ? 'cv-status--danger' : 'cv-status--success'}`}><span className="cv-status__dot" />{quota?.overage ? '超额' : '正常'}</span>
            {unknown && <span className="cv-status cv-status--warning"><span className="cv-status__dot" />未知</span>}
          </span>
        </div>
      </div>
      {loading && <p className="cost__hint">正在加载我的额度…</p>}
      <UsagePanel ownOnly currentUserId={identity.user_id} />
    </section>
  )
}

export function CostView({ identity }: { identity: AuthIdentity }) {
  const [tab, setTab] = useState<AdminTab>('candidates')

  if (!identity.is_admin) return <EmployeeCost identity={identity} />

  return (
    <section className="cost" aria-label="成本治理">
      <header className="cost__head">
        <div>
          <h1 className="cost__title">成本优化与审计</h1>
          <p className="cost__sub">候选、价格、配额与审计均以后端返回为准；前端隐藏不代替授权。</p>
        </div>
      </header>
      <div className="cv-segmented cost__tabs" role="tablist" aria-label="成本治理分区">
        {TABS.map((item) => (
          <button
            key={item.key}
            className={`cv-segmented__item ${tab === item.key ? 'cv-segmented__item--active' : ''}`}
            type="button"
            role="tab"
            aria-selected={tab === item.key}
            onClick={() => setTab(item.key)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <div className="cost__tab-panel" role="tabpanel">
        {tab === 'candidates' && <CandidatesPanel />}
        {tab === 'prices' && <PricesPanel />}
        {tab === 'quotas' && <QuotasPanel />}
        {tab === 'reservations' && <ReservationsPanel />}
        {tab === 'usage' && <UsagePanel ownOnly={false} currentUserId={identity.user_id} />}
        {tab === 'audit' && <AuditPanel />}
      </div>
    </section>
  )
}
