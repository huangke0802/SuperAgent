import { useCallback, useEffect, useRef, useState } from 'react'
import {
  cancelProposal,
  confirmProposal,
  describeError,
  fetchBatch,
  fetchProposal,
  listAdvancements,
  listEvents,
  listProposals,
  listWorkItems,
  resolveTodo,
  retryBatch,
  type Advancement,
  type BatchDetail,
  type InboxEvent,
  type InboxRecord,
  type ProposalDetail,
  type WorkItem,
} from '../api/inbox.ts'

const POLL_MS = 5000

type ViewKey = 'work' | 'events'
type Notice = { tone: 'error' | 'info'; text: string; taskId?: string | null }

function asRecord(value: unknown): InboxRecord {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as InboxRecord)
    : {}
}

function pickText(source: unknown, names: string[], fallback = '—'): string {
  const record = asRecord(source)
  for (const name of names) {
    const value = record[name]
    if (typeof value === 'string' && value.trim()) return value
    if (typeof value === 'number' && Number.isFinite(value)) return String(value)
    if (typeof value === 'boolean') return String(value)
  }
  return fallback
}

function pickValue(source: unknown, names: string[]): unknown {
  const record = asRecord(source)
  for (const name of names) {
    const value = record[name]
    if (value !== undefined && value !== null && value !== '') return value
  }
  return null
}

function pickId(source: unknown, names: string[]): string | null {
  return pickText(source, names, '') || null
}

function errorText(source: unknown): string {
  const record = asRecord(source)
  const error = record['error']
  if (error && typeof error === 'object' && !Array.isArray(error)) {
    const nested = pickText(error, ['message', 'code'], '')
    if (nested) return nested
  }
  return pickText(source, ['error', 'error_message', 'error_code'], '')
}

function pickNumber(source: unknown, names: string[]): number | null {
  const record = asRecord(source)
  for (const name of names) {
    const value = record[name]
    if (typeof value === 'number' && Number.isFinite(value)) return value
    if (typeof value === 'string' && /^-?\d+$/.test(value.trim())) return Number(value.trim())
  }
  return null
}

function pickList(source: unknown, names: string[]): string[] {
  const record = asRecord(source)
  for (const name of names) {
    const value = record[name]
    if (Array.isArray(value)) {
      const items = value
        .map((entry) =>
          typeof entry === 'string'
            ? entry.trim()
            : pickId(entry, ['event_id', 'id', 'external_event_id', 'proposal_id', 'task_id']),
        )
        .filter((entry): entry is string => Boolean(entry))
      if (items.length) return items
    }
    if (typeof value === 'string' && value.trim()) return [value.trim()]
  }
  return []
}

function recordsOf(source: unknown, names: string[]): InboxRecord[] {
  const record = asRecord(source)
  for (const name of names) {
    const value = record[name]
    if (Array.isArray(value)) return value.map(asRecord)
  }
  return []
}

function timeOf(value: unknown): string {
  if (typeof value !== 'string' || !value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString([], {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function normalizeKind(source: unknown): string {
  const explicit = pickText(source, ['kind', 'type', 'item_type', 'work_item_type'], '').toLowerCase()
  const sourceKind = pickText(source, ['source_kind', 'disposition'], '').toLowerCase()
  let raw = explicit || sourceKind
  if ((!raw || raw === 'advancement' || raw === 'unknown' || raw === 'task_link') && sourceKind && sourceKind !== raw) {
    raw = sourceKind
  }
  if (!raw) return 'unknown'
  if (raw === 'task_link') return 'existing_task'
  if (raw === 'task_delivery') return 'task_delivered'
  if (raw.includes('candidate') || raw.includes('draft')) return 'task_candidate'
  if (raw.includes('human') || raw.includes('todo')) return 'human_todo'
  if (raw.includes('existing')) return 'existing_task'
  if (raw.includes('wait') || raw.includes('request')) return 'task_waiting'
  if (raw.includes('accept') || raw.includes('review')) return 'task_accepted'
  if (raw.includes('deliver') || raw.includes('succeeded')) return 'task_delivered'
  if (raw.includes('fail') || raw.includes('interrupt') || raw.includes('error')) return 'task_failed'
  if (raw.includes('summary')) return 'summary'
  if (raw.includes('notify') || raw.includes('notice')) return 'notify'
  if (raw.includes('ignore')) return 'ignore'
  if (raw.includes('advance')) return 'advancement'
  return raw
}

const KIND_LABEL: Record<string, string> = {
  task_candidate: '新任务建议',
  human_todo: '人工待办',
  existing_task: '已有任务',
  task_waiting: '任务等待',
  task_delivered: '已交付',
  task_accepted: '已接受',
  task_failed: '任务失败',
  summary: '摘要',
  notify: '站内提醒',
  ignore: '已过滤',
  advancement: '推进记录',
  unknown: '工作项',
}

function kindLabel(source: unknown): string {
  const kind = normalizeKind(source)
  return KIND_LABEL[kind] ?? kind
}

function statusOf(source: unknown): { label: string; tone: string } {
  const kind = normalizeKind(source)
  const raw = pickText(source, ['status', 'draft_status', 'state'], '').toLowerCase()
  const labelForStatus: Record<string, string> = {
    pending: '待确认',
    open: '待处理',
    processing: '处理中',
    processed: '已处理',
    ignored: '已过滤',
    done: '已完成',
    dismissed: '已忽略',
    consumed: '已创建任务',
    cancelled: '已取消',
    expired: '已过期',
    waiting: '需要你处理',
    waiting_confirmation: '需要你处理',
    queued: '排队中',
    running: '执行中',
    succeeded: '已交付，待审阅',
    accepted: '已接受',
    changes_requested: '要求修改',
    failed: '失败，需要人处理',
    interrupted: '已中断，需要人处理',
    applied: '代答成功',
    escalated: '已交回人工',
    obsolete: '已失效',
  }
  if (!raw) return { label: kindLabel(source), tone: 'cv-status--info' }

  let tone = 'cv-status--info'
  if (raw === 'pending' || raw === 'open' || raw.includes('wait') || raw.includes('escalat')) {
    tone = 'cv-status--warning'
  } else if (raw.includes('fail') || raw.includes('interrupt') || raw.includes('error')) {
    tone = 'cv-status--danger'
  } else if (
    raw === 'done' ||
    raw === 'consumed' ||
    raw === 'succeeded' ||
    raw === 'accepted' ||
    raw === 'applied' ||
    raw === 'dismissed'
  ) {
    tone = 'cv-status--success'
  } else if (raw === 'running' || raw === 'processing') {
    tone = 'cv-status--info cv-status--processing'
  }

  if (kind === 'summary' && raw === 'processed') return { label: '摘要已保存', tone: 'cv-status--success' }
  if (kind === 'ignore' && raw === 'ignored') return { label: '已按规则过滤', tone: 'cv-status--info' }
  if (kind === 'existing_task' && (raw === 'processed' || raw === 'open')) {
    return { label: '已关联任务', tone: 'cv-status--info' }
  }
  if (kind === 'task_waiting' && (raw === 'open' || raw === 'pending')) {
    return { label: '需要你处理', tone: 'cv-status--warning' }
  }
  if (kind === 'task_delivered' && (raw === 'open' || raw === 'processed')) {
    return { label: '已交付，待审阅', tone: 'cv-status--success' }
  }
  if (kind === 'task_accepted' && (raw === 'open' || raw === 'processed')) {
    return { label: '已接受', tone: 'cv-status--success' }
  }
  return { label: labelForStatus[raw] ?? raw, tone }
}

function StatusPill({ label, tone }: { label: string; tone: string }) {
  return (
    <span className={`cv-status ${tone}`} role="status">
      <span className="cv-status__dot" aria-hidden="true" />
      <span className="cv-status__label">{label}</span>
    </span>
  )
}

function titleOf(source: unknown): string {
  return pickText(source, ['title', 'summary', 'question', 'name', 'detail', 'description'], '未命名工作项')
}

function detailOf(source: unknown): string {
  return pickText(source, ['detail', 'description', 'explanation', 'message', 'text', 'summary', 'content'], '')
}

function reasonOf(source: unknown): string {
  return pickText(
    source,
    [
      'triage_reason',
      'priority_reason',
      'waiting_reason',
      'wait_reason',
      'failure_reason',
      'error_message',
      'reason',
    ],
    '',
  )
}

function questionOf(source: unknown): string {
  return pickText(source, ['question', 'question_text', 'request_question', 'waiting_reason', 'wait_reason'], '')
}

function evidenceOf(source: unknown): string[] {
  return pickList(source, ['evidence_refs', 'evidence', 'references'])
}

function configText(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function isCandidatePending(item: WorkItem | null, detail: ProposalDetail | null): boolean {
  const itemIsCandidate = normalizeKind(item) === 'task_candidate'
  const detailIsCandidate = Boolean(detail && normalizeKind(detail) === 'task_candidate')
  if (!itemIsCandidate && !detailIsCandidate) return false
  const source = detailIsCandidate ? detail : item
  let status = pickText(source, ['draft_status', 'status', 'state'], '').toLowerCase()
  if (!status) status = pickText(item, ['draft_status', 'status', 'state'], '').toLowerCase()
  return status === 'pending'
}

function isOpenTodo(item: WorkItem): boolean {
  if (normalizeKind(item) !== 'human_todo') return false
  const status = pickText(item, ['status', 'state'], 'open').toLowerCase()
  return status === 'open' || status === 'pending' || status === ''
}

function workKey(item: WorkItem, index: number): string {
  return pickId(item, ['id', 'work_item_id', 'todo_id', 'item_id']) ?? `work-${index}`
}

function eventKey(event: InboxEvent, index: number): string {
  return pickId(event, ['event_id', 'id', 'external_event_id']) ?? `event-${index}`
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `inbox-${Date.now()}-${Math.floor(Math.random() * 1000000)}`
}

export function InboxView({ onOpenTask }: { onOpenTask: (taskId: string) => void }) {
  const [view, setView] = useState<ViewKey>('work')
  const [workItems, setWorkItems] = useState<WorkItem[]>([])
  const [events, setEvents] = useState<InboxEvent[]>([])
  const [proposals, setProposals] = useState<unknown[]>([])
  const [selectedWorkId, setSelectedWorkId] = useState<string | null>(null)
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null)
  const [directBatchId, setDirectBatchId] = useState<string | null>(null)
  const [directProposalId, setDirectProposalId] = useState<string | null>(null)
  const [batch, setBatch] = useState<BatchDetail | null>(null)
  const [proposalDetail, setProposalDetail] = useState<ProposalDetail | null>(null)
  const [advancements, setAdvancements] = useState<Advancement[]>([])
  const [detailVersion, setDetailVersion] = useState(0)
  const [listError, setListError] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [hidden, setHidden] = useState(document.hidden)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    const onVisibility = () => setHidden(document.hidden)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      mounted.current = false
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  const refresh = useCallback(async () => {
    try {
      const [items, messages, suggestions] = await Promise.all([
        listWorkItems(),
        listEvents(),
        listProposals(),
      ])
      if (!mounted.current) return
      setWorkItems(items)
      setEvents(messages)
      setProposals(suggestions)
      setListError(null)
    } catch (cause) {
      if (mounted.current) setListError(describeError(cause))
    }
  }, [])

  useEffect(() => {
    void refresh()
    if (hidden) return
    const timer = window.setInterval(() => void refresh(), POLL_MS)
    return () => window.clearInterval(timer)
  }, [hidden, refresh])

  useEffect(() => {
    if (view !== 'work' || directBatchId || directProposalId) return
    const keys = workItems.map((item, index) => workKey(item, index))
    if (!keys.length) {
      setSelectedWorkId(null)
    } else if (!selectedWorkId || !keys.includes(selectedWorkId)) {
      setSelectedWorkId(keys[0])
    }
  }, [directBatchId, directProposalId, selectedWorkId, view, workItems])

  useEffect(() => {
    if (view !== 'events') return
    const keys = events.map((event, index) => eventKey(event, index))
    if (!keys.length) {
      setSelectedEventId(null)
    } else if (!selectedEventId || !keys.includes(selectedEventId)) {
      setSelectedEventId(keys[0])
    }
  }, [events, selectedEventId, view])

  const selectedWork = workItems.find((item, index) => workKey(item, index) === selectedWorkId) ?? null
  const selectedEvent = events.find((event, index) => eventKey(event, index) === selectedEventId) ?? null
  const activeBatchId = directBatchId ?? (selectedWork ? pickId(selectedWork, ['batch_id']) : null)
  const activeProposalId =
    directProposalId ?? (selectedWork ? pickId(selectedWork, ['source_proposal_id', 'proposal_id']) : null)
  const activeTaskId = selectedWork ? pickId(selectedWork, ['task_id']) : null

  useEffect(() => {
    setBatch(null)
    setProposalDetail(null)
    setAdvancements([])
    setDetailError(null)
    if (!activeBatchId && !activeProposalId && !activeTaskId) return
    const controller = new AbortController()
    const jobs: Promise<unknown>[] = []
    if (activeBatchId) {
      jobs.push(
        fetchBatch(activeBatchId, controller.signal).then((data) => {
          if (mounted.current) setBatch(data)
        }),
      )
    }
    if (activeProposalId) {
      jobs.push(
        fetchProposal(activeProposalId, controller.signal).then((data) => {
          if (mounted.current) setProposalDetail(data)
        }),
      )
    }
    if (activeTaskId) {
      jobs.push(
        listAdvancements(activeTaskId, controller.signal).then((data) => {
          if (mounted.current) setAdvancements(data)
        }),
      )
    }
    void Promise.all(jobs).catch((cause) => {
      if (mounted.current && !controller.signal.aborted) setDetailError(describeError(cause))
    })
    return () => controller.abort()
  }, [activeBatchId, activeProposalId, activeTaskId, detailVersion])

  const runAction = useCallback(
    async (key: string, action: () => Promise<void>) => {
      setBusy(key)
      setNotice(null)
      try {
        await action()
      } catch (cause) {
        if (mounted.current) setNotice({ tone: 'error', text: describeError(cause) })
      } finally {
        if (mounted.current) setBusy(null)
      }
    },
    [],
  )

  const confirm = (proposalId: string) =>
    void runAction(`confirm:${proposalId}`, async () => {
      const result = await confirmProposal(proposalId)
      setNotice({
        tone: 'info',
        taskId: result.task_id,
        text: result.reused
          ? `重复确认返回原任务 ${result.task_id}，没有重复创建。`
          : `已创建任务 ${result.task_id}，可在任务视图查看执行与交付。`,
      })
      setDetailVersion((value) => value + 1)
      await refresh()
    })

  const cancel = (proposalId: string) =>
    void runAction(`cancel:${proposalId}`, async () => {
      await cancelProposal(proposalId)
      setNotice({ tone: 'info', text: '建议已取消。需要调整目标时请通过既有对话重新提案。' })
      setDetailVersion((value) => value + 1)
      await refresh()
    })

  const resolve = (item: WorkItem, status: 'done' | 'dismissed') => {
    const todoId = pickId(item, ['id', 'todo_id', 'work_item_id'])
    const expectedVersion = pickNumber(item, ['version', 'expected_version'])
    if (!todoId || expectedVersion === null) {
      setNotice({ tone: 'error', text: '工作项缺少标识或版本号，无法安全处理；请刷新后重试。' })
      return
    }
    void runAction(`todo:${todoId}:${status}`, async () => {
      const result = await resolveTodo(todoId, {
        status,
        expected_version: expectedVersion,
        request_id: newRequestId(),
      })
      setNotice({
        tone: 'info',
        text: result.status === 'done' ? '待办已标记为完成。' : '待办已忽略，不再要求处理。',
      })
      setDetailVersion((value) => value + 1)
      await refresh()
    })
  }

  const retry = (batchId: string) =>
    void runAction(`retry:${batchId}`, async () => {
      const result = await retryBatch(batchId)
      setNotice({
        tone: 'info',
        text: `批次 ${result.batch_id ?? batchId} 已按服务端安全核查结果提交重试，当前状态 ${pickText(result, ['status'], 'processing')}。`,
      })
      setDetailVersion((value) => value + 1)
      await refresh()
    })

  const focusWork = (key: string) => {
    setView('work')
    setSelectedWorkId(key)
    setDirectBatchId(null)
    setDirectProposalId(null)
    setNotice(null)
  }

  const focusEvent = (eventId: string) => {
    setView('events')
    setSelectedEventId(eventId)
    setNotice(null)
  }

  const focusBatch = (batchId: string) => {
    setView('work')
    setDirectBatchId(batchId)
    setDirectProposalId(null)
    setNotice(null)
  }

  const focusProposal = (proposalId: string) => {
    setView('work')
    setDirectProposalId(proposalId)
    setDirectBatchId(null)
    setNotice(null)
  }

  const sourceIds = selectedWork ? pickList(selectedWork, ['source_event_ids', 'source_events', 'source_event_id']) : []
  const workStatus = selectedWork ? statusOf(selectedWork) : null
  const detailText = selectedWork ? detailOf(selectedWork) : ''
  const workReason = selectedWork ? reasonOf(selectedWork) : ''
  const question = selectedWork ? questionOf(selectedWork) : ''
  const refs = evidenceOf(selectedWork ?? proposalDetail ?? {})
  const candidatePending = isCandidatePending(selectedWork, proposalDetail)
  const openTodo = selectedWork ? isOpenTodo(selectedWork) : false
  const batchRuns = recordsOf(batch, ['runs'])
  const batchProposals = recordsOf(batch, ['proposals'])
  const proposalActions = recordsOf(proposalDetail, ['actions'])
  const batchError = errorText(batch)
  const proxyAnswer = advancements.find((entry) => {
    const action = pickText(entry, ['action'], '').toLowerCase()
    const status = pickText(entry, ['status'], '').toLowerCase()
    return action === 'answer' && (status === 'applied' || status === 'succeeded' || status === 'success')
  })
  const proxyRefs = proxyAnswer ? evidenceOf(proxyAnswer) : []

  return (
    <section className="inbox" aria-label="收件箱">
      <header className="inbox__head">
        <div className="inbox__heading">
          <h1 className="inbox__title">收件箱 / Inbox</h1>
          <p className="inbox__sub">工作项优先；原消息、来源和真实 Task 链路都保留在服务端。</p>
        </div>
        <div className="cv-segmented" role="group" aria-label="收件箱视图">
          <button
            className={`cv-segmented__item ${view === 'work' ? 'cv-segmented__item--active' : ''}`}
            type="button"
            aria-pressed={view === 'work'}
            onClick={() => setView('work')}
          >
            工作项
          </button>
          <button
            className={`cv-segmented__item ${view === 'events' ? 'cv-segmented__item--active' : ''}`}
            type="button"
            aria-pressed={view === 'events'}
            onClick={() => setView('events')}
          >
            原消息
          </button>
        </div>
      </header>

      <div className="cv-alert inbox__mode-note" role="note">
        <span>
          教学 Mock：来源与模型由服务端固定；自动规则默认关闭；真实渠道（飞书、钉钉、Webhook、邮件）未接入。
        </span>
      </div>

      {notice && (
        <div
          className={`cv-alert inbox__notice ${notice.tone === 'error' ? 'cv-alert--danger' : ''}`}
          role={notice.tone === 'error' ? 'alert' : 'status'}
        >
          <span>{notice.text}</span>
          {notice.taskId && (
            <button
              className="cv-button cv-button--sm cv-button--ghost"
              type="button"
              onClick={() => notice.taskId && onOpenTask(notice.taskId)}
            >
              打开任务 <span className="cv-mono">{notice.taskId.slice(0, 8)}</span>
            </button>
          )}
          <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => setNotice(null)}>
            知道了
          </button>
        </div>
      )}

      {listError && (
        <div className="cv-alert cv-alert--danger inbox__notice" role="alert">
          <span>{listError} · 页面保留上次读取的内容</span>
          <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => void refresh()}>
            重试
          </button>
        </div>
      )}

      <div className="inbox__grid">
        <aside className="inbox__list cv-scrollbar-thin" aria-label={view === 'work' ? '工作项列表' : '原消息列表'}>
          <p className="inbox__list-count">
            {view === 'work' ? `工作项 ${workItems.length} · 建议 ${proposals.length}` : `原消息 ${events.length}`}
          </p>
          {view === 'work' &&
            workItems.map((item, index) => {
              const key = workKey(item, index)
              const status = statusOf(item)
              const active = key === selectedWorkId && !directBatchId && !directProposalId
              return (
                <button
                  key={key}
                  className={`cv-button cv-button--ghost inbox__item ${active ? 'is-active' : ''}`}
                  type="button"
                  aria-current={active ? 'true' : undefined}
                  onClick={() => focusWork(key)}
                >
                  <span className="inbox__item-top">
                    <strong>{titleOf(item)}</strong>
                    <StatusPill {...status} />
                  </span>
                  <span className="inbox__item-meta">
                    {kindLabel(item)} · <span className="cv-mono">{key.slice(0, 12)}</span>
                  </span>
                  <span className="inbox__item-time cv-mono">{timeOf(pickText(item, ['updated_at', 'created_at'], ''))}</span>
                </button>
              )
            })}
          {view === 'work' && workItems.length === 0 && <p className="inbox__empty">还没有工作项。</p>}
          {view === 'events' &&
            events.map((event, index) => {
              const key = eventKey(event, index)
              const active = key === selectedEventId
              const priority = pickText(event, ['priority'], '—')
              return (
                <button
                  key={key}
                  className={`cv-button cv-button--ghost inbox__item ${active ? 'is-active' : ''}`}
                  type="button"
                  aria-current={active ? 'true' : undefined}
                  onClick={() => focusEvent(key)}
                >
                  <span className="inbox__item-top">
                    <strong>{pickText(event, ['source_instance_id', 'external_event_id', 'event_id'], 'Mock 来源')}</strong>
                    <span className="cv-tag cv-tag--neutral">{priority}</span>
                  </span>
                  <span className="inbox__item-text">{pickText(event, ['text', 'message'], '')}</span>
                  <span className="inbox__item-time cv-mono">{timeOf(pickText(event, ['received_at'], ''))}</span>
                </button>
              )
            })}
          {view === 'events' && events.length === 0 && <p className="inbox__empty">还没有原消息。</p>}
        </aside>

        <main className="inbox__detail cv-scrollbar-thin" aria-label={view === 'work' ? '工作项详情' : '原消息详情'}>
          {detailError && (
            <div className="cv-alert cv-alert--danger" role="alert">
              <span>{detailError} · 来源或关联详情暂不可用</span>
            </div>
          )}

          {view === 'work' && !selectedWork && !directBatchId && !directProposalId && (
            <p className="inbox__empty">从左侧选择一条工作项，查看来源、建议和真实任务链路。</p>
          )}

          {view === 'work' && selectedWork && (
            <>
              <div className="inbox__detail-head">
                <h2>{titleOf(selectedWork)}</h2>
                {workStatus && <StatusPill {...workStatus} />}
              </div>
              <div className="inbox__meta">
                <span>类型：<strong>{kindLabel(selectedWork)}</strong></span>
                <span>工作项：<span className="cv-mono">{workKey(selectedWork, workItems.indexOf(selectedWork))}</span></span>
                {pickText(selectedWork, ['priority'], '') && (
                  <span>优先级：<span className="cv-mono">{pickText(selectedWork, ['priority'])}</span></span>
                )}
                {activeTaskId && <span>任务：<span className="cv-mono">{activeTaskId}</span></span>}
                {activeProposalId && <span>建议：<span className="cv-mono">{activeProposalId}</span></span>}
                {pickText(selectedWork, ['created_at'], '') && (
                  <span>收到：<span className="cv-mono">{timeOf(pickText(selectedWork, ['created_at']))}</span></span>
                )}
              </div>

              {(workReason || question || detailText) && (
                <section className="inbox__section">
                  <h3>{question ? '等待原因与原始问题' : '判断说明'}</h3>
                  {question && <p className="inbox__question">{question}</p>}
                  {workReason && <p className="inbox__reason">{workReason}</p>}
                  {detailText && <p className="inbox__description">{detailText}</p>}
                </section>
              )}

              {sourceIds.length > 0 && (
                <section className="inbox__section">
                  <h3>来源消息</h3>
                  <div className="inbox__chips">
                    {sourceIds.map((eventId) => (
                      <button
                        key={eventId}
                        className="cv-button cv-button--sm cv-button--ghost"
                        type="button"
                        onClick={() => focusEvent(eventId)}
                      >
                        <span className="cv-mono">{eventId}</span>
                      </button>
                    ))}
                  </div>
                  <p className="inbox__hint">点击来源标识可查看原文、优先级原因和批次归属。</p>
                </section>
              )}

              {candidatePending && activeProposalId && (
                <section className="inbox__section">
                  <h3>确认建议</h3>
                  <p className="inbox__hint">确认后由服务端事务创建唯一 Task；取消不会停止已有任务。</p>
                  <div className="inbox__actions">
                    <button
                      className="cv-button cv-button--primary"
                      type="button"
                      disabled={busy !== null}
                      onClick={() => confirm(activeProposalId)}
                    >
                      {busy === `confirm:${activeProposalId}` ? '创建中…' : '确认创建任务'}
                    </button>
                    <button
                      className="cv-button cv-button--ghost"
                      type="button"
                      disabled={busy !== null}
                      onClick={() => cancel(activeProposalId)}
                    >
                      取消建议
                    </button>
                  </div>
                </section>
              )}

              {openTodo && (
                <section className="inbox__section">
                  <h3>人工待办</h3>
                  <p className="inbox__hint">处理结论带版本和幂等键；done/dismissed 只改待办，不改任务状态。</p>
                  <div className="inbox__actions">
                    <button className="cv-button cv-button--primary" type="button" disabled={busy !== null} onClick={() => resolve(selectedWork, 'done')}>
                      标记完成
                    </button>
                    <button className="cv-button cv-button--ghost" type="button" disabled={busy !== null} onClick={() => resolve(selectedWork, 'dismissed')}>
                      忽略待办
                    </button>
                  </div>
                </section>
              )}

              {(normalizeKind(selectedWork) === 'existing_task' ||
                normalizeKind(selectedWork) === 'task_waiting' ||
                normalizeKind(selectedWork) === 'task_delivered' ||
                normalizeKind(selectedWork) === 'task_accepted' ||
                normalizeKind(selectedWork) === 'task_failed') &&
                activeTaskId && (
                  <section className="inbox__section">
                    <h3>关联任务</h3>
                    <div className="inbox__actions">
                      <button className="cv-button cv-button--secondary" type="button" onClick={() => onOpenTask(activeTaskId)}>
                        打开任务 <span className="cv-mono">{activeTaskId.slice(0, 8)}</span>
                      </button>
                    </div>
                    <p className="inbox__hint">等待答复请在原任务中提交；本页不能越过 Task 的实际状态。</p>
                  </section>
                )}

              {proxyAnswer && (
                <section className="inbox__section">
                  <h3>代答成功依据</h3>
                  <p className="inbox__description">
                    动作：{pickText(proxyAnswer, ['action'])} · 策略：
                    <span className="cv-mono">
                      {pickText(proxyAnswer, ['policy_id'], '—')} / {pickText(proxyAnswer, ['policy_version'], '—')}
                    </span>
                  </p>
                  {proxyRefs.length > 0 && (
                    <ul className="inbox__evidence">
                      {proxyRefs.map((ref) => (
                        <li key={ref} className="cv-mono">{ref}</li>
                      ))}
                    </ul>
                  )}
                  <p className="inbox__hint">只展示证据引用，不输出未授权的资料正文。</p>
                </section>
              )}

              {refs.length > 0 && !proxyAnswer && (
                <section className="inbox__section">
                  <h3>证据引用</h3>
                  <ul className="inbox__evidence">
                    {refs.map((ref) => (
                      <li key={ref} className="cv-mono">{ref}</li>
                    ))}
                  </ul>
                </section>
              )}

              {advancements.length > 0 && (
                <section className="inbox__section">
                  <h3>推进历史</h3>
                  <div className="inbox__history cv-scrollbar-thin">
                    {advancements.map((entry, index) => (
                      <article
                        className="inbox__history-item"
                        key={`${pickText(entry, ['advancement_id', 'request_id'], 'entry')}-${index}`}
                      >
                        <header className="inbox__history-head">
                          <strong>{pickText(entry, ['action'], '—')}</strong>
                          <span className="cv-mono">{timeOf(pickText(entry, ['created_at'], ''))}</span>
                        </header>
                        <p className="inbox__history-meta">
                          请求 <span className="cv-mono">{pickText(entry, ['request_id'], '—')}</span> · 问题版本{' '}
                          <span className="cv-mono">{pickText(entry, ['question_version', 'version'], '—')}</span> · 状态{' '}
                          <span className="cv-mono">{pickText(entry, ['status'], '—')}</span>
                        </p>
                        {pickText(entry, ['reason'], '') && <p className="inbox__description">{pickText(entry, ['reason'])}</p>}
                        {pickText(entry, ['answer'], '') && (
                          <p className="inbox__description">答复：{pickText(entry, ['answer'])}</p>
                        )}
                        {evidenceOf(entry).length > 0 && (
                          <p className="inbox__history-meta">
                            依据 <span className="cv-mono">{evidenceOf(entry).join('、')}</span> · 策略{' '}
                            <span className="cv-mono">
                              {pickText(entry, ['policy_id'], '—')} / {pickText(entry, ['policy_version'], '—')}
                            </span>
                          </p>
                        )}
                      </article>
                    ))}
                  </div>
                </section>
              )}

              {batch && (
                <section className="inbox__section">
                  <h3>Batch 详情 <span className="cv-tag cv-tag--neutral">Mock 模型</span></h3>
                  <div className="inbox__meta">
                    <span>批次：<span className="cv-mono">{pickText(batch, ['batch_id'], '—')}</span></span>
                    <span>状态：<span className="cv-mono">{pickText(batch, ['status'], '—')}</span></span>
                    <span>当前尝试：<span className="cv-mono">{pickText(batch, ['active_attempt'], '—')}</span></span>
                    <span>下次重试：<span className="cv-mono">{timeOf(pickText(batch, ['next_retry_at'], ''))}</span></span>
                  </div>
                  <p className="inbox__hint">固定事件集合：</p>
                  <div className="inbox__chips">
                    {pickList(batch, ['event_ids']).map((eventId) => (
                      <button
                        key={eventId}
                        className="cv-button cv-button--sm cv-button--ghost"
                        type="button"
                        onClick={() => focusEvent(eventId)}
                      >
                        <span className="cv-mono">{eventId}</span>
                      </button>
                    ))}
                  </div>
                  <h4 className="inbox__subhead">运行尝试</h4>
                  {batchRuns.length === 0 && <p className="inbox__hint">还没有运行记录。</p>}
                  <div className="inbox__runs cv-scrollbar-thin">
                    {batchRuns.map((run, index) => (
                      <article className="inbox__run" key={`${pickText(run, ['attempt', 'attempt_no'], String(index))}-${index}`}>
                        <div className="inbox__history-head">
                          <strong>尝试 <span className="cv-mono">{pickText(run, ['attempt', 'attempt_no'], '—')}</span></strong>
                          <span className="cv-mono">{pickText(run, ['status'], '—')}</span>
                        </div>
                        <p className="inbox__history-meta">
                          运行 <span className="cv-mono">{pickText(run, ['run_id'], '—')}</span> · 用途{' '}
                          <span className="cv-mono">{pickText(run, ['purpose'], '—')}</span> · 清理确认{' '}
                          <span className="cv-mono">{pickText(run, ['cleanup_confirmed'], '—')}</span>
                        </p>
                        <p className="inbox__history-meta">
                          开始 <span className="cv-mono">{timeOf(pickText(run, ['started_at'], ''))}</span> · 结束{' '}
                          <span className="cv-mono">{timeOf(pickText(run, ['finished_at'], ''))}</span>
                        </p>
                        {errorText(run) && <p className="inbox__reason">{errorText(run)}</p>}
                      </article>
                    ))}
                  </div>
                  {(batchError || pickText(batch, ['next_retry_at'], '')) && (
                    <p className="inbox__reason">
                      {batchError || `服务端安排下次重试：${timeOf(pickText(batch, ['next_retry_at']))}`}
                    </p>
                  )}
                  {batchProposals.length > 0 && (
                    <>
                      <h4 className="inbox__subhead">建议</h4>
                      <div className="inbox__chips">
                        {batchProposals.map((item, index) => {
                          const proposalId = pickText(item, ['proposal_id', 'id'], '')
                          return proposalId ? (
                            <button
                              key={`${proposalId}-${index}`}
                              className="cv-button cv-button--sm cv-button--ghost"
                              type="button"
                              onClick={() => focusProposal(proposalId)}
                            >
                              <span className="cv-mono">{proposalId}</span>
                            </button>
                          ) : null
                        })}
                      </div>
                    </>
                  )}
                  {(pickText(batch, ['status'], '').toLowerCase() === 'failed' ||
                    pickText(batch, ['status'], '').toLowerCase() === 'interrupted') && activeBatchId && (
                    <div className="inbox__actions">
                      <button
                        className="cv-button cv-button--ghost"
                        type="button"
                        disabled={busy !== null}
                        onClick={() => retry(activeBatchId)}
                      >
                        {busy === `retry:${activeBatchId}` ? '提交重试中…' : '重试本批次'}
                      </button>
                    </div>
                  )}
                  <p className="inbox__hint">重试只由服务端在确认旧进程已停止且未超过次数上限后执行。</p>
                </section>
              )}

              {proposalDetail && (
                <section className="inbox__section">
                  <h3>建议详情</h3>
                  <div className="inbox__meta">
                    <span>建议：<span className="cv-mono">{pickText(proposalDetail, ['proposal_id'], '—')}</span></span>
                    <span>分支：<span className="cv-mono">{pickText(proposalDetail, ['disposition'], '—')}</span></span>
                    <span>草案：<span className="cv-mono">{pickText(proposalDetail, ['draft_status', 'status'], '—')}</span></span>
                    <span>到期：<span className="cv-mono">{timeOf(pickText(proposalDetail, ['expires_at'], ''))}</span></span>
                    {pickText(proposalDetail, ['task_id'], '') && (
                      <span>任务：<span className="cv-mono">{pickText(proposalDetail, ['task_id'])}</span></span>
                    )}
                  </div>
                  {pickText(proposalDetail, ['explanation', 'detail'], '') && (
                    <p className="inbox__description">{pickText(proposalDetail, ['explanation', 'detail'])}</p>
                  )}
                  <p className="inbox__subhead">来源事件</p>
                  <div className="inbox__chips">
                    {pickList(proposalDetail, ['source_events', 'source_event_ids']).map((eventId) => (
                      <button
                        key={eventId}
                        className="cv-button cv-button--sm cv-button--ghost"
                        type="button"
                        onClick={() => focusEvent(eventId)}
                      >
                        <span className="cv-mono">{eventId}</span>
                      </button>
                    ))}
                  </div>
                  <p className="inbox__subhead">配置摘要</p>
                  <pre className="inbox__code cv-mono cv-scrollbar-thin">
                    {configText(pickValue(proposalDetail, ['config_summary', 'payload', 'summary']))}
                  </pre>
                  {proposalActions.length > 0 && (
                    <p className="inbox__hint">
                      可执行动作：
                      <span className="cv-mono">
                        {proposalActions
                          .map(
                            (action) =>
                              `${pickText(action, ['kind'], '动作')}（${pickText(action, ['status'], '—')}）`,
                          )
                          .join('、')}
                      </span>
                    </p>
                  )}
                </section>
              )}
            </>
          )}

          {view === 'events' && !selectedEvent && <p className="inbox__empty">从左侧选择一条原消息，查看安全原文和分级原因。</p>}
          {view === 'events' && selectedEvent && (
            <>
              <div className="inbox__detail-head">
                <h2>{pickText(selectedEvent, ['source_instance_id', 'external_event_id', 'event_id'], '原消息')}</h2>
                <span className="cv-tag cv-tag--neutral">{pickText(selectedEvent, ['priority'], '—')}</span>
              </div>
              <div className="inbox__meta">
                <span>消息：<span className="cv-mono">{pickText(selectedEvent, ['event_id', 'id'], '—')}</span></span>
                <span>外部 ID：<span className="cv-mono">{pickText(selectedEvent, ['external_event_id'], '—')}</span></span>
                <span>来源实例：<span className="cv-mono">{pickText(selectedEvent, ['source_instance_id'], '—')}</span></span>
                <span>会话：<span className="cv-mono">{pickText(selectedEvent, ['chat_id'], '—')}</span></span>
                <span>线程：<span className="cv-mono">{pickText(selectedEvent, ['thread_id'], '—')}</span></span>
                <span>收到：<span className="cv-mono">{timeOf(pickText(selectedEvent, ['received_at'], ''))}</span></span>
                <span>发生：<span className="cv-mono">{timeOf(pickText(selectedEvent, ['occurred_at'], ''))}</span></span>
                <span>状态：<span className="cv-mono">{pickText(selectedEvent, ['status'], '—')}</span></span>
              </div>
              <section className="inbox__section">
                <h3>分级原因</h3>
                <p className="inbox__reason">
                  {pickText(selectedEvent, ['triage_reason', 'priority_reason'], '服务端未提供分级原因。')}
                </p>
              </section>
              <section className="inbox__section">
                <h3>安全原文 <span className="cv-tag cv-tag--neutral">Mock 来源</span></h3>
                <pre className="inbox__original cv-mono cv-scrollbar-thin">{pickText(selectedEvent, ['text', 'message'], '')}</pre>
                <p className="inbox__hint">
                  原文按纯文本展示，脚本不会执行。
                  {selectedEvent.truncated === true && ' 内容已按 UTF-8 边界截断，不能进入自动规则。'}
                </p>
              </section>
              {pickText(selectedEvent, ['batch_id'], '') && (
                <section className="inbox__section">
                  <h3>批次</h3>
                  <button
                    className="cv-button cv-button--secondary"
                    type="button"
                    onClick={() => focusBatch(pickText(selectedEvent, ['batch_id']))}
                  >
                    查看批次 <span className="cv-mono">{pickText(selectedEvent, ['batch_id']).slice(0, 8)}</span>
                  </button>
                </section>
              )}
            </>
          )}
        </main>
      </div>
    </section>
  )
}
