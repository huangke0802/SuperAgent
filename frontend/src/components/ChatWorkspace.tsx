import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import {
  describeError,
  type ChatError,
  type ChatMessage,
  type ChatSession,
  type MessagesResponse,
  type SessionStatus,
  type StreamOutcome,
  type Usage,
  createSession,
  fetchMessages,
  listSessions,
  requestStop,
  sendMessage,
} from '../api/chat'
import { ServiceStatus } from './ServiceStatus'

type Notice = { tone: 'error' | 'info'; text: string }

type Phase = 'sending' | 'streaming' | 'stopping'

/** One send as it is on screen, until history has the final reply. */
type Pending = {
  key: number
  sent: string
  runId: string | null
  text: string
  phase: Phase
  /** False once our connection is gone while the turn may still be running. */
  live: boolean
  truncated: boolean
  error: ChatError | null
  usage: Usage | null
  unsaved: boolean
  finalStatus: string | null
}

type Row =
  | { kind: 'history'; message: ChatMessage }
  | {
      kind: 'pending'
      pending: Pending
      /** The persisted reply of the same run, if history already has it. */
      persisted: ChatMessage | null
    }

type Chip = { text: string; emphasis?: boolean }

const TERMINAL = new Set(['succeeded', 'failed', 'cancelled', 'timed_out'])
const LIVE = new Set(['pending', 'sending', 'streaming', 'stopping'])

const SESSION_LABEL: Record<SessionStatus, string> = {
  idle: '可发送',
  running: '生成中',
  save_failed: '回复未保存',
  blocked: '已阻止',
}

const END_LABEL: Record<string, string> = {
  cancelled: '已停止',
  timed_out: '运行超时',
}

const SESSION_TONE: Record<SessionStatus, string> = {
  idle: 'cv-status--success',
  running: 'cv-status--info cv-status--processing',
  save_failed: 'cv-status--warning',
  blocked: 'cv-status--danger',
}

/** What each refusal means for the person looking at the screen. */
const ERROR_LABEL: Record<string, string> = {
  SESSION_RUNNING: '这个对话还在生成回复，请等待结束或先停止。',
  SESSION_BLOCKED: '这个对话已被阻止，暂不能发送。请按提示处理后新建对话。',
  SESSION_SAVE_FAILED: '上一轮回复没能保存，这个对话已暂停发送。请新建对话。',
  RESUME_UNSUPPORTED: '当前执行环境不支持在同一个对话里继续，请新建对话。',
  RESUME_ENVIRONMENT_CHANGED: '执行环境已改变，无法继续这个对话，请新建对话。',
  RESUME_REFERENCE_MISSING: '上一轮没有留下可恢复的 CLI 会话，无法继续，请新建对话。',
  save_failed: '回复没能保存到数据库',
}

function errorText(error: ChatError): string {
  return ERROR_LABEL[error.code] ?? error.message
}

function formatTime(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function sessionLabel(session: ChatSession): string {
  if (session.status !== 'idle') return SESSION_LABEL[session.status]
  return formatTime(session.updated_at) || '新对话'
}

function mostRecent(list: ChatSession[]): ChatSession | null {
  let latest: ChatSession | null = null
  for (const item of list) {
    if (!latest || (Date.parse(item.updated_at ?? '') || 0) > (Date.parse(latest.updated_at ?? '') || 0)) {
      latest = item
    }
  }
  return latest
}

type UsageLine = { label: string; value: string | null; note: string | null }

/** Usage lines built only from reported numbers: nothing unknown is shown as zero. */
function usageLines(usage: Usage): UsageLine[] {
  const counts: string[] = []
  if (usage.input_tokens != null) counts.push(`输入 ${usage.input_tokens}`)
  if (usage.output_tokens != null) counts.push(`输出 ${usage.output_tokens}`)
  if (usage.cache_read_tokens != null) counts.push(`缓存读取 ${usage.cache_read_tokens}`)
  if (usage.cache_write_tokens != null) counts.push(`缓存写入 ${usage.cache_write_tokens}`)
  const lines: UsageLine[] = [
    { label: '用量', value: counts.length ? `${counts.join(' · ')} tokens` : null, note: counts.length ? null : '未上报' },
  ]
  if (usage.cost != null) {
    const prefix = usage.currency === 'USD' ? '$' : `${usage.currency ?? ''} `
    lines.push({ label: '费用', value: `${prefix}${usage.cost.toFixed(4)}`, note: usage.estimated ? '估算' : null })
  } else {
    lines.push({ label: '费用', value: null, note: '未提供' })
  }
  if (usage.source?.startsWith('mock')) lines.push({ label: '来源', value: null, note: '测试数据' })
  return lines
}

function mergeRows(history: ChatMessage[], pending: Pending | null): Row[] {
  const rows: Row[] = []
  let placed = false
  for (const message of history) {
    const sameRun = pending?.runId != null && message.run_id === pending.runId
    if (sameRun && message.role === 'assistant') {
      // History wins once the reply is final (after a refresh or a reload).
      if (!pending || TERMINAL.has(message.status ?? '')) {
        rows.push({ kind: 'history', message })
      } else {
        rows.push({ kind: 'pending', pending, persisted: message })
      }
      placed = true
      continue
    }
    if (sameRun && message.role === 'user') continue // shown from `pending`
    rows.push({ kind: 'history', message })
  }
  if (pending && !placed) rows.push({ kind: 'pending', pending, persisted: null })
  return rows
}

export function ChatWorkspace({
  onCreateTask,
}: {
  onCreateTask?: (goal: string, sourceSessionId: string | null) => void
}) {
  const [sessions, setSessions] = useState<ChatSession[] | null>(null)
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [history, setHistory] = useState<MessagesResponse | null>(null)
  const [historyFailed, setHistoryFailed] = useState(false)
  const [pending, setPending] = useState<Pending | null>(null)
  const [draft, setDraft] = useState('')
  const [notice, setNotice] = useState<Notice | null>(null)
  const [sending, setSending] = useState(false)
  const [settling, setSettling] = useState(false)
  const [stopping, setStopping] = useState(false)

  const streamRef = useRef<AbortController | null>(null)
  const pendingKey = useRef(0)
  const historyRequest = useRef(0)
  const messagesRef = useRef<HTMLDivElement | null>(null)
  const stickToBottom = useRef(true)
  // Bumped whenever the person picks or starts a chat, so a slow first load
  // cannot pull them away from it.
  const viewRequest = useRef(0)
  const mounted = useRef(true)

  /** Unsubscribe only: the server keeps running the turn. */
  const stopStream = useCallback(() => {
    streamRef.current?.abort()
    streamRef.current = null
  }, [])

  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await listSessions())
    } catch (error) {
      setNotice({ tone: 'error', text: `无法加载对话列表：${describeError(error)}` })
    }
  }, [])

  const loadHistory = useCallback(async (id: string): Promise<MessagesResponse | null> => {
    const request = ++historyRequest.current
    try {
      const data = await fetchMessages(id)
      const current = request === historyRequest.current
      if (current) {
        setHistory(data)
        setHistoryFailed(false)
      }
      return current ? data : null
    } catch (error) {
      if (request === historyRequest.current) {
        setHistoryFailed(true)
        setNotice({ tone: 'error', text: `无法加载消息：${describeError(error)}` })
      }
      return null
    }
  }, [])

  useEffect(() => {
    const view = viewRequest.current
    let alive = true
    void (async () => {
      try {
        const list = await listSessions()
        if (!alive) return
        setSessions(list)
        // Reopening the page lands in the chat that was used most recently.
        const latest = mostRecent(list)
        if (latest && viewRequest.current === view) {
          setSessionId(latest.session_id)
          void loadHistory(latest.session_id)
        }
      } catch (error) {
        if (alive) setNotice({ tone: 'error', text: `无法加载对话列表：${describeError(error)}` })
      }
    })()
    return () => {
      alive = false
      mounted.current = false
      streamRef.current?.abort()
    }
  }, [loadHistory])

  const reset = useCallback(() => {
    viewRequest.current += 1
    stopStream()
    setPending(null)
    setStopping(false)
    setSettling(false)
    setNotice(null)
  }, [stopStream])

  const selectSession = useCallback(
    (id: string) => {
      reset()
      setSessionId(id)
      setHistory(null)
      setHistoryFailed(false)
      void loadHistory(id)
    },
    [loadHistory, reset],
  )

  const startNewChat = useCallback(() => {
    reset()
    setSessionId(null)
    setHistory(null)
    setHistoryFailed(false)
  }, [reset])

  const patchPending = useCallback((key: number, patch: Partial<Pending> | ((value: Pending) => Partial<Pending>)) => {
    setPending((value) => {
      if (!value || value.key !== key) return value
      return { ...value, ...(typeof patch === 'function' ? patch(value) : patch) }
    })
  }, [])

  const dropPending = useCallback((key: number) => {
    setPending((value) => (value?.key === key ? null : value))
  }, [])

  /** The stream ended: find out what really happened and show the truth. */
  const settle = useCallback(
    async (outcome: StreamOutcome, id: string, key: number, content: string, runId: string | null) => {
      if (outcome.kind === 'aborted') return // switched chat or left the page on purpose

      if (outcome.kind === 'finished') {
        const data = await loadHistory(id)
        if (data && outcome.saved) {
          dropPending(key) // history has the complete reply
        } else {
          // Not saved, or history is unavailable: keep what was received on screen.
          patchPending(key, { live: false, unsaved: true, finalStatus: outcome.status })
        }
        await refreshSessions()
        if (!outcome.saved) {
          setNotice({
            tone: 'error',
            text: '回复没能保存到数据库。已收到的内容显示在上方，这个对话已暂停发送。',
          })
        }
        return
      }

      // `closed` or `invalid`: the turn's state is unknown until we look it up.
      const data = await loadHistory(id)
      await refreshSessions()
      if (runId == null) {
        // The server may not have received the message at all.
        dropPending(key)
        const delivered = data?.messages.some(
          (message) => message.role === 'user' && message.content === content,
        )
        if (delivered) {
          setNotice({ tone: 'info', text: '连接在确认前中断，但消息已送达，后台正在处理。' })
        } else {
          setDraft((value) => value || content)
          setNotice({
            tone: 'error',
            text: '连接在服务端确认前中断。已保留你的输入，可以重新发送。',
          })
        }
        return
      }
      const reply = data?.messages.find((message) => message.run_id === runId && message.role === 'assistant')
      if (reply && TERMINAL.has(reply.status ?? '')) {
        dropPending(key)
      } else {
        patchPending(key, { live: false })
      }
      setNotice({
        tone: 'error',
        text:
          outcome.kind === 'invalid'
            ? `${outcome.detail}，连接已关闭。`
            : '连接异常中断。回复可能仍在后台生成，可以刷新查看最新状态。',
      })
    },
    [dropPending, loadHistory, patchPending, refreshSessions],
  )

  const send = useCallback(async () => {
    const content = draft
    if (!content.trim() || streamRef.current) return
    viewRequest.current += 1
    const view = viewRequest.current
    setDraft('')
    setNotice(null)
    setSending(true)
    let id = sessionId ?? ''
    try {
      if (!id) {
        // The chat is created on the first send, so empty chats do not pile up.
        id = (await createSession()).session_id
        setSessionId(id)
        void refreshSessions()
        void loadHistory(id) // from here on the status line follows the server
      }
      const key = ++pendingKey.current
      const controller = new AbortController()
      streamRef.current = controller
      setPending({
        key,
        sent: content,
        runId: null,
        text: '',
        phase: 'sending',
        live: true,
        truncated: false,
        error: null,
        usage: null,
        unsaved: false,
        finalStatus: null,
      })
      let runId: string | null = null
      const outcome = await sendMessage(id, content, controller.signal, (event) => {
        const data = event.data
        if (event.event === 'accepted') {
          runId = event.run_id
          patchPending(key, { runId })
          void refreshSessions() // the server names the chat after this message
        } else if (event.event === 'started') {
          patchPending(key, { phase: 'streaming' })
        } else if (event.event === 'output') {
          patchPending(key, (value) => ({
            text: value.text + String(data.text ?? ''),
            truncated: value.truncated || data.truncated === true,
          }))
        } else if (event.event === 'usage') {
          patchPending(key, { usage: data as unknown as Usage })
        } else if (event.event === 'error') {
          patchPending(key, {
            error: { code: String(data.code ?? 'unknown'), message: String(data.message ?? '') },
          })
        }
      })
      streamRef.current = null
      if (controller.signal.aborted) {
        // Another chat was opened or the page is going away: nothing to settle.
        // If this turn is still the one on screen (its module was reloaded), look up the truth.
        if (mounted.current && viewRequest.current === view) {
          const data = await loadHistory(id)
          if (data && data.status !== 'running') dropPending(key)
          else patchPending(key, { live: false })
        }
        return
      }
      setSettling(true)
      await settle(outcome, id, key, content, runId)
    } catch (error) {
      // Refused before anything started: nothing was sent, so the text is kept.
      streamRef.current = null
      dropPending(pendingKey.current)
      setDraft((value) => value || content)
      const failure = error as ChatError
      setNotice({ tone: 'error', text: ERROR_LABEL[failure.code] ?? describeError(error) })
      if (id) void loadHistory(id) // a refusal usually means our view is out of date
    } finally {
      setSending(false)
      setSettling(false)
    }
  }, [draft, dropPending, loadHistory, patchPending, refreshSessions, sessionId, settle])

  const stop = useCallback(async () => {
    if (!sessionId) return
    try {
      const result = await requestStop(sessionId)
      if (!result.accepted) {
        await loadHistory(sessionId)
        return
      }
      setStopping(true)
      if (pending?.live) {
        patchPending(pending.key, { phase: 'stopping' })
        return // the stream will bring the final state
      }
      // Not streaming here (for example after a reload): look the result up shortly.
      for (let attempt = 0; attempt < 12; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 500))
        const data = await loadHistory(sessionId)
        if (!data || data.status !== 'running') break
      }
      setStopping(false)
    } catch (error) {
      setStopping(false)
      setNotice({ tone: 'error', text: `停止失败：${describeError(error)}` })
    }
  }, [loadHistory, patchPending, pending, sessionId])

  const blocked = history?.status === 'blocked' || history?.status === 'save_failed'
  const generating = pending?.live === true
  const backgroundRunning =
    sessionId != null && history?.status === 'running' && !generating && !settling

  const rows = mergeRows(history?.messages ?? [], pending)
  const title = sessionId
    ? (sessions?.find((item) => item.session_id === sessionId)?.title ??
      history?.messages?.[0]?.content?.slice(0, 30) ??
      '对话')
    : '新对话'

  useLayoutEffect(() => {
    const node = messagesRef.current
    if (node && stickToBottom.current) node.scrollTop = node.scrollHeight
  }, [rows, sessionId])

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter sends; Shift+Enter is a new line; an input method's Enter confirms candidates.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (!generating && !blocked && !sending) void send()
    }
  }

  const reload = () => sessionId && void loadHistory(sessionId)

  return (
    <>
      <section className="threads" aria-label="Agent 与对话列表">
        <ul className="thread-list cv-scrollbar-thin">
          <li className="thread thread--super">
            <span className="agent-avatar" aria-hidden="true">✦</span>
            <span className="thread__name">SuperAgent</span>
            <span className="thread__shared">默认 Agent</span>
          </li>
          <li className="thread-group" aria-hidden="true">
            对话
            <span className="thread-group__count">{sessions?.length ?? 0}</span>
          </li>
          {sessions?.map((item) => {
            const active = item.session_id === sessionId
            return (
              <li key={item.session_id}>
                <button
                  type="button"
                  className={`thread chat-session${active ? ' is-active' : ''}`}
                  aria-current={active ? 'true' : undefined}
                  onClick={() => selectSession(item.session_id)}
                >
                  <span className="demo-thread-label">
                    <span className="thread__name">{item.title}</span>
                    <span className="chat-session-state">{sessionLabel(item)}</span>
                  </span>
                </button>
              </li>
            )
          })}
          {sessions === null && <li className="thread-empty">正在加载对话…</li>}
          {sessions?.length === 0 && <li className="thread-empty">还没有对话，发一条消息开始</li>}
        </ul>
        <button className="new-chat" type="button" onClick={startNewChat}>
          ＋ 新建对话
        </button>
      </section>

      <main className="chat" aria-label="对话工作台">
        <div className="demo-chat-head">
          <span className="chat-title">{title}</span>
          {sessionId &&
            (history ? (
              <span className={`cv-status ${SESSION_TONE[generating ? 'running' : history.status]}`} role="status">
                <span className="cv-status__dot" aria-hidden="true" />
                <span className="cv-status__label">
                  {SESSION_LABEL[generating ? 'running' : history.status]}
                </span>
              </span>
            ) : (
              <span className="demo-muted">{historyFailed ? '加载失败' : '加载中…'}</span>
            ))}
          {!sessionId && <span className="demo-muted">发送第一条消息时创建对话</span>}
        </div>

        <ServiceStatus />

        {history?.error && (
          <div className="chat-banner chat-banner--error" role="alert">
            <span>{errorText(history.error)}</span>
            <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={startNewChat}>
              新建对话
            </button>
          </div>
        )}
        {backgroundRunning && (
          <div className="chat-banner" role="status">
            <span>{stopping ? '正在停止…' : '回复正在后台生成，关闭页面不会中断运行。'}</span>
            <span className="chat-banner__actions">
              {!stopping && (
                <button
                  className="cv-button cv-button--sm cv-button--danger"
                  type="button"
                  onClick={() => void stop()}
                >
                  停止
                </button>
              )}
              <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={reload}>
                刷新
              </button>
            </span>
          </div>
        )}
        {historyFailed && sessionId && (
          <div className="chat-banner chat-banner--error" role="alert">
            <span>无法加载这个对话的消息。</span>
            <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={reload}>
              重试
            </button>
          </div>
        )}
        {notice && (
          <div
            className={`chat-banner chat-banner--${notice.tone}`}
            role={notice.tone === 'error' ? 'alert' : 'status'}
          >
            <span>{notice.text}</span>
            <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => setNotice(null)}>
              知道了
            </button>
          </div>
        )}

        <div
          className="messages cv-scrollbar-thin"
          ref={messagesRef}
          role="log"
          aria-label="对话消息"
          onScroll={(event) => {
            const node = event.currentTarget
            stickToBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 80
          }}
        >
          {rows.length === 0 ? (
            <div className="demo-welcome">
              <h1>你想完成什么工作？</h1>
              <p>消息会交给默认 Agent 执行，回复实时显示。当前使用测试 CLI，返回的是测试数据；资料上传与 Agent 选择后续实现。</p>
            </div>
          ) : (
            rows.map((row) => <MessageRow key={row.kind === 'history' ? row.message.message_id : `pending-${row.pending.key}`} row={row} />)
          )}
        </div>

        <form
          className="composer"
          onSubmit={(event) => {
            event.preventDefault()
            if (generating) void stop()
            else void send()
          }}
        >
          <textarea
            className="composer__input"
            rows={2}
            value={draft}
            disabled={blocked}
            placeholder={blocked ? '这个对话已暂停发送，请新建对话' : '描述你想完成的工作'}
            aria-label="消息内容"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="composer__row">
            <span className="composer__hint">
              {generating ? '生成中 · Enter 换行，点击按钮停止' : 'Enter 发送 · Shift+Enter 换行'}
            </span>
            <div className="composer__actions">
              {onCreateTask && draft.trim() && !generating && (
                <button
                  className="cv-button cv-button--sm cv-button--ghost"
                  type="button"
                  title="把当前输入作为任务目标，在任务页确认后提交"
                  onClick={() => onCreateTask(draft.trim(), sessionId)}
                >
                  转为任务
                </button>
              )}
              {generating ? (
                <button
                  className="send is-stop"
                  type="submit"
                  aria-label="停止生成"
                  title="停止生成"
                  disabled={pending?.phase === 'stopping'}
                >
                  ■
                </button>
              ) : (
                <button
                  className="send"
                  type="submit"
                  aria-label="发送消息"
                  title="发送"
                  disabled={blocked || sending || !draft.trim()}
                >
                  ↑
                </button>
              )}
            </div>
          </div>
        </form>
      </main>

      <aside className="panel" aria-label="Agent 工作信息">
        <section className="panel__block">
          <div className="agent-card">
            <div className="agent-card__who">
              <span className="agent-avatar agent-card__avatar" aria-hidden="true">✦</span>
              <div className="agent-card__text">
                <h3 className="agent-card__name">SuperAgent</h3>
                <p className="agent-card__sub">理解目标，协调工作</p>
                <span className="demo-project">默认 Agent · 通过 CLI 执行</span>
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

function MessageRow({ row }: { row: Row }) {
  if (row.kind === 'history') {
    const message = row.message
    if (message.role === 'user') {
      return (
        <div className="msg msg--user">
          <div className="bubble">{message.content}</div>
        </div>
      )
    }
    return (
      <AssistantBubble
        text={message.content}
        status={message.status}
        truncated={message.truncated}
        error={message.error}
        usage={message.usage}
        time={formatTime(message.created_at)}
      />
    )
  }
  const { pending, persisted } = row
  const final = !pending.live && TERMINAL.has(persisted?.status ?? '')
  return (
    <>
      <div className="msg msg--user">
        <div className="bubble">{pending.sent}</div>
      </div>
      <AssistantBubble
        // Once history holds the final reply, that is what is shown.
        text={final ? (persisted?.content ?? '') : pending.text}
        status={final ? (persisted?.status ?? null) : pending.live ? pending.phase : (persisted?.status ?? pending.finalStatus)}
        truncated={pending.truncated || (persisted?.truncated ?? false)}
        error={pending.error ?? persisted?.error ?? null}
        usage={pending.usage ?? persisted?.usage ?? null}
        unsaved={pending.unsaved}
        disconnected={!pending.live && !final && persisted != null}
      />
    </>
  )
}

function AssistantBubble({
  text,
  status,
  truncated,
  error,
  usage,
  time,
  unsaved = false,
  disconnected = false,
}: {
  text: string
  status: string | null
  truncated: boolean
  error: ChatError | null
  usage: Usage | null
  time?: string
  unsaved?: boolean
  disconnected?: boolean
}) {
  const live = status != null && LIVE.has(status)
  const waiting = status === 'sending' ? '正在提交…' : status === 'stopping' ? '正在停止…' : '正在思考…'
  // A failure that produced no text shows its reason in place of the reply.
  const shown = text || (!live && error ? error.message : '')
  const failed = status === 'failed' || status === 'timed_out'
  const lines = usage ? usageLines(usage) : null

  const chips: Chip[] = []
  if (disconnected) chips.push({ text: '连接已断开 · 后台继续生成' })
  else   if (status === 'pending') chips.push({ text: '已接收，等待启动' })
    if (status === 'sending' || status === 'streaming') {
      chips.push({ text: status === 'sending' ? '发送中' : '生成中' })
    }
  if (status === 'stopping') chips.push({ text: '停止中' })
  if (status === 'cancelled') chips.push({ text: END_LABEL.cancelled })
  if (status === 'timed_out') chips.push({ text: END_LABEL.timed_out, emphasis: true })
  if (truncated) chips.push({ text: '回复过长，已截断' })
  if (unsaved) chips.push({ text: ERROR_LABEL.save_failed, emphasis: true })
  if (error) chips.push({ text: errorText(error), emphasis: failed })

  return (
    <div className="msg msg--agent">
      <div className="bubble">
        {/* A turn in progress shows its waiting marker even before any text arrives. */}
        {(shown || live) && (
          <div
            className={`text chat-text${live ? ' is-streaming' : ''}${!text && error ? ' is-error' : ''}`}
            data-waiting={live ? waiting : undefined}
          >
            {shown}
          </div>
        )}
        {chips.length > 0 && (
          <div className="chat-meta">
            {chips.map((chip) => (
              <span key={chip.text} className={`stopped-chip${chip.emphasis ? ' chat-chip--error' : ''}`}>
                {chip.text}
              </span>
            ))}
          </div>
        )}
        {(lines || time) && (
          <div className="chat-meta chat-meta--quiet">
            {lines?.map((line) => (
              <span key={line.label}>
                {line.label}{' '}
                {line.value != null && <span className="cv-mono">{line.value}</span>}
                {line.note && (line.value != null ? `（${line.note}）` : line.note)}
              </span>
            ))}
            {time && <span className="cv-mono">{time}</span>}
          </div>
        )}
      </div>
    </div>
  )
}
