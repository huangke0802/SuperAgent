import { useCallback, useEffect, useRef, useState } from 'react'
import {
  cancelTask,
  createTask,
  describeError,
  fetchEvents,
  fetchTask,
  listArtifacts,
  listTasks,
  listTemplates,
  previewArtifact,
  reviewTask,
  type InputTemplate,
  type Task,
  type TaskArtifact,
  type TaskDetail,
  type TaskEvent,
  type TaskStatus,
} from '../api/tasks'

const POLL_MS = 3000
const TERMINAL = new Set<TaskStatus>(['succeeded', 'failed', 'cancelled', 'interrupted'])

const STATUS_LABEL: Record<TaskStatus, string> = {
  queued: '排队中',
  running: '执行中',
  succeeded: '已完成，待查看结果',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断，请检查资源',
}

const STATUS_TONE: Record<TaskStatus, string> = {
  queued: 'cv-status--info',
  running: 'cv-status--info cv-status--processing',
  succeeded: 'cv-status--success',
  failed: 'cv-status--danger',
  cancelled: 'cv-status--info',
  interrupted: 'cv-status--warning',
}

const EVENT_LABEL: Record<TaskEvent['type'], string> = {
  started: '启动',
  output: '输出',
  warning: '提醒',
  error: '错误',
  finished: '结束',
}

function timeOf(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString([], { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function statusOf(task: Task): { label: string; tone: string } {
  if (task.status === 'running' && task.stop_requested) {
    return { label: '停止中', tone: 'cv-status--warning' }
  }
  return { label: STATUS_LABEL[task.status], tone: STATUS_TONE[task.status] }
}

function StatusBadge({ task }: { task: Task }) {
  const status = statusOf(task)
  return (
    <span className={`cv-status ${status.tone}`} role="status">
      <span className="cv-status__dot" aria-hidden="true" />
      <span className="cv-status__label">{status.label}</span>
    </span>
  )
}

type Notice = { tone: 'error' | 'info'; text: string }

type CreateDialogProps = {
  templates: InputTemplate[]
  initialGoal: string
  sourceSessionId: string | null
  parentTaskId: string | null
  onClose: () => void
  onCreated: (taskId: string) => void
}

function CreateTaskDialog({ templates, initialGoal, sourceSessionId, parentTaskId, onClose, onCreated }: CreateDialogProps) {
  const [title, setTitle] = useState('')
  const [goal, setGoal] = useState(initialGoal)
  const [criteria, setCriteria] = useState('')
  const [templateId, setTemplateId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!goal.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      const created = await createTask({
        title: title.trim() || undefined,
        goal: goal.trim(),
        source_session_id: sourceSessionId,
        acceptance_criteria: criteria
          .split('\n')
          .map((item) => item.trim())
          .filter(Boolean),
        input_template_id: templateId,
        parent_task_id: parentTaskId,
      })
      onCreated(created.task_id)
    } catch (cause) {
      setError(describeError(cause))
    } finally {
      setBusy(false)
    }
  }

  const options: { id: string | null; label: string }[] = [
    { id: null, label: '不使用' },
    ...templates.map((item) => ({ id: item.id, label: item.name })),
  ]

  return (
    <div className="modal" role="presentation">
      <div className="modal__backdrop" onClick={onClose} />
      <div className="modal__card" role="dialog" aria-modal="true" aria-labelledby="new-task-title">
        <h2 className="modal__title" id="new-task-title">新建任务</h2>
        <p className="demo-muted">
          由你确认目标后提交。测试 CLI 返回的是 Mock 测试数据，不代表真实 Agent 执行结果。
        </p>
        {parentTaskId && (
          <p className="demo-muted">返工任务将关联父任务 <span className="cv-mono">{parentTaskId.slice(0, 8)}</span>。</p>
        )}
        <div className="tasks__form">
          <label className="cv-field">
            <span className="cv-field__label">标题（可留空，由目标生成）</span>
            <span className="cv-field__control">
              <input className="cv-input" value={title} placeholder="可留空" onChange={(event) => setTitle(event.target.value)} />
            </span>
          </label>
          <label className="cv-field">
            <span className="cv-field__label">目标</span>
            <textarea
              className="cv-textarea"
              rows={4}
              value={goal}
              placeholder="描述希望完成的工作"
              onChange={(event) => setGoal(event.target.value)}
            />
          </label>
          <label className="cv-field">
            <span className="cv-field__label">验收要求（每行一条，可留空）</span>
            <textarea
              className="cv-textarea"
              rows={3}
              value={criteria}
              placeholder="例如：附带规则说明文件"
              onChange={(event) => setCriteria(event.target.value)}
            />
          </label>
          <div className="cv-field">
            <span className="cv-field__label">输入模板</span>
            <div className="cv-segmented" role="group" aria-label="输入模板">
              {options.map((item) => (
                <button
                  key={item.id ?? 'none'}
                  type="button"
                  className={`cv-segmented__item ${templateId === item.id ? 'cv-segmented__item--active' : ''}`}
                  aria-pressed={templateId === item.id}
                  onClick={() => setTemplateId(item.id)}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <span className="cv-field__helper">
              {templates.find((item) => item.id === templateId)?.description ??
                '模板由服务端复制到任务工作区；页面不能指定程序、工作目录或凭据。'}
            </span>
          </div>
          {error && <p className="cv-field__helper cv-field__helper--error" role="alert">{error}</p>}
        </div>
        <div className="modal__actions">
          <button className="cv-button cv-button--ghost" type="button" onClick={onClose}>取消</button>
          <button
            className="cv-button cv-button--primary"
            type="button"
            disabled={!goal.trim() || busy}
            onClick={() => void submit()}
          >
            {busy ? '提交中…' : '确认并提交'}
          </button>
        </div>
      </div>
    </div>
  )
}

export function TasksView({
  prefill,
  sourceSessionId,
  onPrefillUsed,
  initialTaskId,
  onInitialTaskUsed,
}: {
  prefill: string | null
  sourceSessionId: string | null
  onPrefillUsed: () => void
  initialTaskId: string | null
  onInitialTaskUsed: () => void
}) {
  const [tasks, setTasks] = useState<Task[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [events, setEvents] = useState<TaskEvent[]>([])
  const [artifacts, setArtifacts] = useState<TaskArtifact[]>([])
  const [templates, setTemplates] = useState<InputTemplate[]>([])
  const [listError, setListError] = useState<string | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [dialog, setDialog] = useState(false)
  const [parentTaskId, setParentTaskId] = useState<string | null>(null)
  const [dialogGoal, setDialogGoal] = useState('')
  const [dialogSourceSessionId, setDialogSourceSessionId] = useState<string | null>(null)
  const [preview, setPreview] = useState<{ name: string; text: string | null; reason: string | null } | null>(null)
  const [reviewComment, setReviewComment] = useState('')
  const [hidden, setHidden] = useState(document.hidden)
  const cursor = useRef<string | null>(null)
  const round = useRef(0)
  const mounted = useRef(true)
  const logRef = useRef<HTMLDivElement | null>(null)
  const stickToBottom = useRef(true)

  useEffect(() => {
    mounted.current = true
    const onVisibility = () => setHidden(document.hidden)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      mounted.current = false
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  useEffect(() => {
    if (!prefill) return
    setDialogGoal(prefill)
    setDialogSourceSessionId(sourceSessionId)
    setParentTaskId(null)
    setDialog(true)
    onPrefillUsed()
  }, [prefill, sourceSessionId, onPrefillUsed])

  useEffect(() => {
    if (!initialTaskId) return
    select(initialTaskId)
    onInitialTaskUsed()
  }, [initialTaskId, onInitialTaskUsed])

  const refreshList = useCallback(async () => {
    try {
      const list = await listTasks()
      if (mounted.current) {
        setTasks(list)
        setListError(null)
      }
    } catch (cause) {
      // Keep the last known list: a failed poll is not fresh data.
      if (mounted.current) setListError(describeError(cause))
    }
  }, [])

  const loadDetail = useCallback(async (taskId: string) => {
    const request = ++round.current
    try {
      const [data, page] = await Promise.all([
        fetchTask(taskId),
        fetchEvents(taskId, cursor.current, 50),
      ])
      if (!mounted.current || request !== round.current) return
      setDetail(data)
      if (page.events.length) {
        setEvents((previous) => [...previous, ...page.events])
      }
      cursor.current = page.last_cursor ?? cursor.current
      setDetailError(null)
      if (TERMINAL.has(data.status)) {
        setArtifacts(await listArtifacts(taskId))
      }
    } catch (cause) {
      if (mounted.current && request === round.current) setDetailError(describeError(cause))
    }
  }, [])

  useEffect(() => {
    void refreshList()
    void listTemplates().then(setTemplates).catch(() => setTemplates([]))
    if (hidden) return
    const timer = window.setInterval(() => void refreshList(), POLL_MS)
    return () => window.clearInterval(timer)
  }, [hidden, refreshList])

  useEffect(() => {
    if (!selectedId || hidden) return
    void loadDetail(selectedId)
    // A terminal task never gets another poll; hidden or unmounted stops it too.
    if (detail && TERMINAL.has(detail.status)) return
    const timer = window.setInterval(() => void loadDetail(selectedId), POLL_MS)
    return () => window.clearInterval(timer)
  }, [selectedId, hidden, detail?.status, loadDetail])

  useEffect(() => {
    const node = logRef.current
    if (node && stickToBottom.current) node.scrollTop = node.scrollHeight
  }, [events])

  const select = (taskId: string) => {
    round.current += 1
    setSelectedId(taskId)
    setDetail(null)
    setEvents([])
    setArtifacts([])
    setDetailError(null)
    setReviewComment('')
    cursor.current = null
    stickToBottom.current = true
  }

  const stop = async () => {
    if (!selectedId) return
    try {
      const result = await cancelTask(selectedId)
      setNotice({
        tone: 'info',
        text: result.accepted
          ? '停止请求已登记。任务会在运行确认结束后进入终态。'
          : `任务已处于 ${STATUS_LABEL[result.status]}，无需重复停止。`,
      })
      void loadDetail(selectedId)
    } catch (cause) {
      setNotice({ tone: 'error', text: `停止失败：${describeError(cause)}` })
    }
  }

  const submitReview = async (status: 'accepted' | 'changes_requested') => {
    if (!selectedId) return
    try {
      const result = await reviewTask(selectedId, status, reviewComment.trim() || null)
      setDetail((previous) =>
        previous
          ? {
              ...previous,
              review_status: result.review_status,
              reviewer: result.reviewer,
              reviewed_at: result.reviewed_at,
              review_comment: result.review_comment,
            }
          : previous,
      )
      setNotice({ tone: 'info', text: '审阅结论已保存，执行结果与运行状态没有改变。' })
    } catch (cause) {
      setNotice({ tone: 'error', text: `审阅失败：${describeError(cause)}` })
    }
  }

  const openPreview = async (artifact: TaskArtifact) => {
    if (!selectedId) return
    try {
      const data = await previewArtifact(selectedId, artifact.artifact_id)
      setPreview({ name: data.name, text: data.text, reason: data.reason })
    } catch (cause) {
      setNotice({ tone: 'error', text: `预览失败：${describeError(cause)}` })
    }
  }

  const queue = tasks.filter((item) => item.status === 'queued').sort((a, b) => a.created_at.localeCompare(b.created_at))
  const queuePosition = selectedId ? queue.findIndex((item) => item.task_id === selectedId) + 1 : 0
  const run = detail?.run ?? null
  const phase = !detail
    ? '加载中'
    : detail.status === 'queued'
      ? '等待领取'
      : detail.status === 'running'
        ? run?.started
          ? 'CLI 执行中'
          : '已领取，等待启动'
        : STATUS_LABEL[detail.status]

  return (
    <section className="tasks" aria-label="任务">
      <header className="tasks__head">
        <div>
          <h1 className="tasks__title">任务</h1>
          <p className="tasks__sub">
            队列、Worker 与 Watchdog · 当前使用 Mock 测试 CLI，交付内容与用量均为测试数据。
          </p>
        </div>
        <button
          className="cv-button cv-button--primary"
          type="button"
          onClick={() => {
            setDialogGoal('')
            setDialogSourceSessionId(null)
            setParentTaskId(null)
            setDialog(true)
          }}
        >
          新建任务
        </button>
      </header>

      {notice && (
        <div className={`cv-alert ${notice.tone === 'error' ? 'cv-alert--danger' : ''} tasks__notice`} role={notice.tone === 'error' ? 'alert' : 'status'}>
          <span>{notice.text}</span>
          <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => setNotice(null)}>
            知道了
          </button>
        </div>
      )}

      <div className="tasks__grid">
        <aside className="tasks__list cv-scrollbar-thin" aria-label="任务列表">
          {listError && <p className="tasks__error" role="alert">{listError} · 保留上次结果</p>}
          {tasks.length === 0 && !listError && <p className="demo-muted">还没有任务，新建一条开始。</p>}
          {tasks.map((task) => {
            const active = task.task_id === selectedId
            return (
              <button
                key={task.task_id}
                type="button"
                className={`tasks__item ${active ? 'is-active' : ''}`}
                aria-current={active ? 'true' : undefined}
                onClick={() => select(task.task_id)}
              >
                <span className="tasks__item-top">
                  <strong>{task.title}</strong>
                  <StatusBadge task={task} />
                </span>
                <span className="tasks__item-id cv-mono">{task.task_id.slice(0, 12)}</span>
                <span className="tasks__item-time cv-mono">{timeOf(task.created_at)}</span>
              </button>
            )
          })}
        </aside>

        <main className="tasks__detail" aria-label="任务详情">
          {!selectedId && <p className="demo-muted">从左侧选择一条任务，查看进度、运行事件和交付文件。</p>}
          {detailError && (
            <div className="cv-alert cv-alert--danger" role="alert">
              <span>{detailError} · 页面保留上次显示的内容</span>
              <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => void loadDetail(selectedId!)}>
                重试
              </button>
            </div>
          )}
          {detail && (
            <>
              <div className="tasks__detail-head">
                <h2>{detail.title}</h2>
                <StatusBadge task={detail} />
              </div>
              <div className="tasks__meta">
                <span>阶段：<strong>{phase}</strong></span>
                {detail.status === 'queued' && <span>队列位置：<span className="cv-mono">{queuePosition || '—'}</span></span>}
                <span>任务标识：<span className="cv-mono">{detail.task_id.slice(0, 12)}</span></span>
                {detail.source_session_id && <span>来源会话：<span className="cv-mono">{detail.source_session_id.slice(0, 12)}</span></span>}
                {run && <span>运行：<span className="cv-mono">{run.cli} / {run.environment}</span></span>}
                <span>更新：<span className="cv-mono">{timeOf(detail.updated_at)}</span></span>
              </div>
              {detail.status === 'running' && detail.stop_requested && (
                <p className="cv-alert">停止请求已提交，等待运行确认结束后进入终态。</p>
              )}
              {run?.warnings.length ? (
                <p className="cv-alert" role="status">
                  {run.warnings.map((item) => item.content).join(' · ')}
                </p>
              ) : null}

              <section className="tasks__section">
                <h3>目标与验收</h3>
                <p className="tasks__goal">{detail.goal}</p>
                {detail.acceptance_criteria.length > 0 ? (
                  <ol className="tasks__criteria">
                    {detail.acceptance_criteria.map((item) => <li key={item}>{item}</li>)}
                  </ol>
                ) : (
                  <p className="demo-muted">未提供验收要求；可以在返工任务中补充。</p>
                )}
              </section>

              {run?.result && (
                <section className="tasks__section">
                  <h3>最终说明 <span className="cv-tag cv-tag--neutral">Mock 测试数据</span></h3>
                  <pre className="tasks__result cv-mono">{run.result}</pre>
                  {run.truncated && <p className="demo-muted">输出或结果超过保存上限，已截断。</p>}
                </section>
              )}

              <section className="tasks__section">
                <h3>运行事件</h3>
                <div
                  className="tasks__log cv-mono cv-scrollbar-thin"
                  ref={logRef}
                  role="log"
                  aria-label="任务运行事件"
                  onScroll={(event) => {
                    const node = event.currentTarget
                    stickToBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 80
                  }}
                >
                  {events.length === 0 && <p className="demo-muted">还没有运行事件。</p>}
                  {events.map((item) => (
                    <div className={`tasks__event tasks__event--${item.type}`} key={item.sequence}>
                      <span className="tasks__event-seq">{item.sequence}</span>
                      <span className="tasks__event-type">{EVENT_LABEL[item.type]}</span>
                      <span className="tasks__event-text">{item.content || '—'}</span>
                      <span className="tasks__event-time">{timeOf(item.created_at)}</span>
                    </div>
                  ))}
                </div>
              </section>

              {artifacts.length > 0 && (
                <section className="tasks__section">
                  <h3>交付文件 <span className="cv-tag cv-tag--neutral">Mock 测试数据</span></h3>
                  <ul className="tasks__artifacts">
                    {artifacts.map((item) => (
                      <li key={item.artifact_id}>
                        <span className="tasks__artifact-name">{item.name}</span>
                        <span className="cv-tag cv-tag--neutral">{item.type}</span>
                        <span className="cv-mono tasks__artifact-size">{item.size} B</span>
                        <a className="cv-button cv-button--sm cv-button--ghost" href={item.download_url} download>
                          下载
                        </a>
                        <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => void openPreview(item)}>
                          预览
                        </button>
                      </li>
                    ))}
                  </ul>
                  <p className="demo-muted">HTML 作为附件下载，页面只显示文本预览，不执行其中的脚本。</p>
                </section>
              )}

              {detail.review_status !== 'pending' && (
                <p className="cv-alert" role="status">
                  审阅：{detail.review_status === 'accepted' ? '接受' : '要求修改'}
                  {detail.review_comment ? ` · ${detail.review_comment}` : ''}
                  {detail.reviewed_at ? ` · ${timeOf(detail.reviewed_at)}` : ''}
                </p>
              )}
              {TERMINAL.has(detail.status) && (
                <section className="tasks__section">
                  <h3>审阅</h3>
                  <textarea
                    className="cv-textarea"
                    rows={2}
                    value={reviewComment}
                    placeholder="审阅说明（可选）"
                    onChange={(event) => setReviewComment(event.target.value)}
                  />
                  <div className="tasks__actions">
                    <button className="cv-button cv-button--secondary" type="button" onClick={() => void submitReview('accepted')}>
                      接受结果
                    </button>
                    <button className="cv-button cv-button--ghost" type="button" onClick={() => void submitReview('changes_requested')}>
                      要求修改
                    </button>
                    <button
                      className="cv-button cv-button--ghost"
                      type="button"
                      onClick={() => {
                        setDialogGoal(detail.goal)
                        setDialogSourceSessionId(detail.source_session_id)
                        setParentTaskId(detail.task_id)
                        setDialog(true)
                      }}
                    >
                      新建返工任务
                    </button>
                  </div>
                  <p className="demo-muted">
                    运行结束且清理确认后才能审阅；审阅不会改变运行结果，也不会重新执行任务。
                  </p>
                </section>
              )}

              {(detail.status === 'running' || detail.status === 'queued') && (
                <div className="tasks__actions">
                  <button className="cv-button cv-button--danger" type="button" onClick={() => void stop()}>
                    停止任务
                  </button>
                </div>
              )}
            </>
          )}
        </main>
      </div>

      {dialog && (
        <CreateTaskDialog
          sourceSessionId={dialogSourceSessionId}
          templates={templates}
          initialGoal={dialogGoal}
          parentTaskId={parentTaskId}
          onClose={() => setDialog(false)}
          onCreated={(taskId) => {
            setDialog(false)
            select(taskId)
            void refreshList()
          }}
        />
      )}
      {preview && (
        <div className="modal" role="presentation">
          <div className="modal__backdrop" onClick={() => setPreview(null)} />
          <div className="modal__card" role="dialog" aria-modal="true" aria-labelledby="preview-title">
            <h2 className="modal__title" id="preview-title">{preview.name}</h2>
            <p className="demo-muted">仅文本预览，不执行不可信内容。</p>
            <pre className="tasks__result cv-mono">
              {preview.text ?? preview.reason ?? '没有可预览的文本'}
            </pre>
            <div className="modal__actions">
              <button className="cv-button cv-button--ghost" type="button" onClick={() => setPreview(null)}>
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
