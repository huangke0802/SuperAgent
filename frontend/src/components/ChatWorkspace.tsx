import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import {
  describeError,
  type ChatError,
  type ChatMessage,
  type ChatSession,
  type MessagesResponse,
  type RunTrace,
  type SessionStatus,
  type TraceEvent,
  type StreamOutcome,
  type Usage,
  archiveSession,
  createSession,
  deleteSession,
  fetchMessages,
  fetchTrace,
  listSessions,
  renameSession,
  requestStop,
  sendMessage,
} from '../api/chat'
import { listSelections, setSelection, type Model, type Selection } from '../api/models'
import {
  cancelDraft,
  confirmDraft,
  continueDraft,
  listDrafts,
  type TaskDraft,
  type TaskDraftStatus,
} from '../api/taskDrafts'
import { ServiceStatus } from './ServiceStatus'

type Notice = { tone: 'error' | 'info'; text: string }

type Phase = 'sending' | 'streaming' | 'stopping'

type DraftAction = 'confirm' | 'cancel' | 'continue'

type DraftRun = {
  key: number
  draftId: string
  title: string
  runId: string | null
  phase: 'sending' | 'streaming' | 'done'
  text: string
  truncated: boolean
  error: ChatError | null
  usage: Usage | null
  unsaved: boolean
  finalStatus: string | null
  live: boolean
}

type SessionScope = 'active' | 'archived'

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

function selectionKey(selection: Selection): string {
  return `${selection.cli_key}::${selection.binding_id}`
}

function modelRef(model: Model): string {
  return model.call_id || model.call_name
}

function selectionRef(selection: Selection): string {
  if (selection.model_ref) return selection.model_ref
  if (selection.default_model_id) return selection.default_model_id
  const first = selection.models.find((model) => model.available) ?? selection.models[0]
  return first ? modelRef(first) : ''
}

function modelLabel(model: Model): string {
  return model.display_name || model.call_name || model.call_id
}

function selectedModel(selection: Selection): Model | null {
  const ref = selectionRef(selection)
  if (!ref) return null
  return (
    selection.models.find((model) => model.id === ref) ??
    selection.models.find((model) => model.call_id === ref) ??
    selection.models.find((model) => model.call_name === ref) ??
    null
  )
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
  onOpenTask,
}: {
  onCreateTask?: (goal: string, sourceSessionId: string | null) => void
  onOpenTask?: (taskId: string) => void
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
  const [traceTarget, setTraceTarget] = useState<{ sessionId: string; runId: string } | null>(null)
  const [sessionScope, setSessionScope] = useState<SessionScope>('active')
  const [menuSessionId, setMenuSessionId] = useState<string | null>(null)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<ChatSession | null>(null)
  const [busySessionId, setBusySessionId] = useState<string | null>(null)
  const [selections, setSelections] = useState<Selection[]>([])
  const [activeSelectionKey, setActiveSelectionKey] = useState<string | null>(null)
  const [modelMenuOpen, setModelMenuOpen] = useState(false)
  const [modelSearch, setModelSearch] = useState('')
  const [modelSwitching, setModelSwitching] = useState(false)
  const [taskDrafts, setTaskDrafts] = useState<TaskDraft[]>([])
  const [draftBusy, setDraftBusy] = useState<{ draftId: string; action: DraftAction } | null>(null)
  const [draftRun, setDraftRun] = useState<DraftRun | null>(null)

  const streamRef = useRef<AbortController | null>(null)
  const pendingKey = useRef(0)
  const historyRequest = useRef(0)
  const draftRequest = useRef(0)
  const draftRunKey = useRef(0)
  const draftActionRef = useRef<{ draftId: string; action: DraftAction } | null>(null)
  // Continuing a draft is not cancelled when the page is left: the run keeps going.
  const draftStreamRef = useRef<AbortController | null>(null)
  const messagesRef = useRef<HTMLDivElement | null>(null)
  const stickToBottom = useRef(true)
  // Bumped whenever the person picks or starts a chat, so a slow first load
  // cannot pull them away from it.
  const viewRequest = useRef(0)
  const mounted = useRef(true)
  const modelSearchRef = useRef<HTMLInputElement | null>(null)

  /** Unsubscribe only: the server keeps running the turn. */
  const stopStream = useCallback(() => {
    streamRef.current?.abort()
    streamRef.current = null
  }, [])

  const refreshDrafts = useCallback(async (id: string | null) => {
    const request = ++draftRequest.current
    if (!id) {
      setTaskDrafts([])
      return
    }
    try {
      const drafts = await listDrafts(id)
      if (request === draftRequest.current) setTaskDrafts(drafts)
    } catch {
      // Failures stay silent here: the last known list is still truthful.
    }
  }, [])

  const refreshSessions = useCallback(
    async (scope: SessionScope = sessionScope) => {
      try {
        setSessions(await listSessions(scope === 'archived'))
      } catch (error) {
        setNotice({ tone: 'error', text: `无法加载对话列表：${describeError(error)}` })
      }
    },
    [sessionScope],
  )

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

  // Drafts are server-owned: load them whenever the open session changes.
  useEffect(() => {
    void refreshDrafts(sessionId)
    setDraftRun(null)
    return () => {
      draftRequest.current += 1
    }
  }, [refreshDrafts, sessionId])

  // The composer chip comes from resolved selections. Discovery failures stay
  // silent (401 is signalled by the API layer): chatting still works.
  useEffect(() => {
    const controller = new AbortController()
    let alive = true
    void (async () => {
      try {
        const loaded = await listSelections(controller.signal)
        if (!alive) return
        setSelections(loaded)
        setActiveSelectionKey((previous) => {
          if (previous && loaded.some((item) => selectionKey(item) === previous)) return previous
          return loaded.length ? selectionKey(loaded[0]!) : null
        })
      } catch {
        // No selections means no chip; the backend error is already reported.
      }
    })()
    return () => {
      alive = false
      controller.abort()
    }
  }, [])

  useEffect(() => {
    if (!modelMenuOpen) return
    modelSearchRef.current?.focus()
    const onPointerDown = (event: MouseEvent) => {
      if (event.target instanceof Element && event.target.closest('[data-model-picker]')) return
      setModelMenuOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setModelMenuOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [modelMenuOpen])

  const reset = useCallback(() => {
    viewRequest.current += 1
    stopStream()
    setPending(null)
    setStopping(false)
    setSettling(false)
    setNotice(null)
    setTraceTarget(null)
    setMenuSessionId(null)
    setRenamingId(null)
    setDeleteTarget(null)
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

  const switchSessionScope = useCallback(
    (scope: SessionScope) => {
      if (scope === sessionScope) return
      const view = ++viewRequest.current
      stopStream()
      setPending(null)
      setStopping(false)
      setSettling(false)
      setNotice(null)
      setTraceTarget(null)
      setMenuSessionId(null)
      setRenamingId(null)
      setDeleteTarget(null)
      setSessionScope(scope)
      setSessions(null)
      setSessionId(null)
      setHistory(null)
      setHistoryFailed(false)
      void (async () => {
        try {
          const list = await listSessions(scope === 'archived')
          if (viewRequest.current === view) setSessions(list)
        } catch (error) {
          if (viewRequest.current === view) {
            setNotice({ tone: 'error', text: `无法加载对话列表：${describeError(error)}` })
          }
        }
      })()
    },
    [sessionScope, stopStream],
  )

  useEffect(() => {
    if (!menuSessionId) return
    const onPointerDown = (event: MouseEvent) => {
      if (event.target instanceof Element && event.target.closest('[data-session-menu]')) return
      setMenuSessionId(null)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuSessionId(null)
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [menuSessionId])

  const beginRename = useCallback((session: ChatSession) => {
    setMenuSessionId(null)
    setRenamingId(session.session_id)
    setRenameDraft(session.title)
  }, [])

  const saveRename = useCallback(
    async (session: ChatSession) => {
      const title = renameDraft.trim()
      if (!title) {
        setNotice({ tone: 'error', text: '标题不能为空。' })
        return
      }
      setBusySessionId(session.session_id)
      try {
        const updated = await renameSession(session.session_id, title)
        setSessions((list) =>
          list?.map((item) => (item.session_id === updated.session_id ? updated : item)) ?? list,
        )
        setRenamingId(null)
      } catch (error) {
        setNotice({ tone: 'error', text: `重命名失败：${describeError(error)}` })
      } finally {
        setBusySessionId(null)
      }
    },
    [renameDraft],
  )

  const changeArchive = useCallback(
    async (session: ChatSession, archived: boolean) => {
      setMenuSessionId(null)
      setBusySessionId(session.session_id)
      try {
        await archiveSession(session.session_id, archived)
        if (archived && sessionId === session.session_id) startNewChat()
        await refreshSessions()
        setNotice({
          tone: 'info',
          text: archived ? '对话已归档，可在「已归档」中恢复。' : '对话已恢复到进行列表。',
        })
      } catch (error) {
        setNotice({ tone: 'error', text: `${archived ? '归档' : '恢复'}失败：${describeError(error)}` })
      } finally {
        setBusySessionId(null)
      }
    },
    [refreshSessions, sessionId, startNewChat],
  )

  const confirmDelete = useCallback(async () => {
    if (!deleteTarget) return
    const target = deleteTarget
    setBusySessionId(target.session_id)
    try {
      await deleteSession(target.session_id)
      setDeleteTarget(null)
      if (sessionId === target.session_id) startNewChat()
      await refreshSessions()
      setNotice({ tone: 'info', text: '对话已删除。' })
    } catch (error) {
      setNotice({ tone: 'error', text: `删除失败：${describeError(error)}` })
    } finally {
      setBusySessionId(null)
    }
  }, [deleteTarget, refreshSessions, sessionId, startNewChat])

  const patchPending = useCallback((key: number, patch: Partial<Pending> | ((value: Pending) => Partial<Pending>)) => {
    setPending((value) => {
      if (!value || value.key !== key) return value
      return { ...value, ...(typeof patch === 'function' ? patch(value) : patch) }
    })
  }, [])

  const dropPending = useCallback((key: number) => {
    setPending((value) => (value?.key === key ? null : value))
  }, [])

  const patchDraftRun = useCallback(
    (key: number, patch: Partial<DraftRun> | ((value: DraftRun) => Partial<DraftRun>)) => {
      setDraftRun((value) => {
        if (!value || value.key !== key) return value
        return { ...value, ...(typeof patch === 'function' ? patch(value) : patch) }
      })
    },
    [],
  )

  const handleDraftAction = useCallback(
    async (draft: TaskDraft, action: 'confirm' | 'cancel') => {
      const id = sessionId
      if (!id || draftActionRef.current || draftStreamRef.current) return
      const busy = { draftId: draft.draft_id, action }
      draftActionRef.current = busy
      setDraftBusy(busy)
      setNotice(null)
      try {
        if (action === 'confirm') await confirmDraft(id, draft.draft_id)
        else await cancelDraft(id, draft.draft_id)
        setNotice({
          tone: 'info',
          text: action === 'confirm' ? '草案已确认，可继续创建任务。' : '草案已取消，未创建任务。',
        })
      } catch (error) {
        setNotice({
          tone: 'error',
          text: `${action === 'confirm' ? '确认' : '取消'}失败：${describeError(error)}`,
        })
      } finally {
        draftActionRef.current = null
        setDraftBusy(null)
        await refreshDrafts(id)
      }
    },
    [refreshDrafts, sessionId],
  )

  const startDraftContinue = useCallback(
    async (draft: TaskDraft) => {
      const id = sessionId
      if (!id || draftActionRef.current || draftStreamRef.current || streamRef.current) return
      const busy = { draftId: draft.draft_id, action: 'continue' as const }
      draftActionRef.current = busy
      draftStreamRef.current = new AbortController()
      const signal = draftStreamRef.current.signal
      const key = ++draftRunKey.current
      setDraftBusy(busy)
      setNotice(null)
      setDraftRun({
        key,
        draftId: draft.draft_id,
        title: draft.title,
        runId: null,
        phase: 'sending',
        text: '',
        truncated: false,
        error: null,
        usage: null,
        unsaved: false,
        finalStatus: null,
        live: true,
      })
      try {
        const outcome = await continueDraft(id, draft.draft_id, signal, (event) => {
          const data = event.data
          if (event.event === 'accepted') patchDraftRun(key, { runId: event.run_id, phase: 'sending' })
          else if (event.event === 'started') patchDraftRun(key, { phase: 'streaming' })
          else if (event.event === 'output') {
            patchDraftRun(key, (value) => ({
              text: value.text + String(data.text ?? ''),
              truncated: value.truncated || data.truncated === true,
            }))
          } else if (event.event === 'usage') {
            patchDraftRun(key, { usage: data as unknown as Usage })
          } else if (event.event === 'error') {
            patchDraftRun(key, {
              error: { code: String(data.code ?? 'unknown'), message: String(data.message ?? '') },
            })
            void refreshDrafts(id)
          } else if (event.event === 'finished') {
            void refreshDrafts(id)
          }
        })
        patchDraftRun(key, {
          live: false,
          phase: 'done',
          finalStatus: outcome.kind === 'finished' ? outcome.status : null,
          unsaved: outcome.kind === 'finished' && !outcome.saved,
        })
        if (outcome.kind === 'invalid') setNotice({ tone: 'error', text: outcome.detail })
        else if (outcome.kind === 'closed') {
          setNotice({ tone: 'error', text: '继续创建的连接已断开，任务状态以服务端为准。' })
        }
        await refreshDrafts(id)
      } catch (error) {
        patchDraftRun(key, { live: false, phase: 'done' })
        setNotice({ tone: 'error', text: `继续创建失败：${describeError(error)}` })
        await refreshDrafts(id)
      } finally {
        draftStreamRef.current = null
        draftActionRef.current = null
        setDraftBusy(null)
      }
    },
    [patchDraftRun, refreshDrafts, sessionId],
  )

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
        await refreshDrafts(id)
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
      await refreshDrafts(id)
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
    [dropPending, loadHistory, patchPending, refreshDrafts, refreshSessions],
  )

  const send = useCallback(async () => {
    const content = draft
    if (!content.trim() || streamRef.current || draftStreamRef.current) return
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
          void refreshDrafts(id)
        } else if (event.event === 'finished') {
          void refreshDrafts(id)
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
      if (id) {
        void loadHistory(id) // a refusal usually means our view is out of date
        void refreshDrafts(id)
      }
    } finally {
      setSending(false)
      setSettling(false)
    }
  }, [draft, dropPending, loadHistory, patchPending, refreshDrafts, refreshSessions, sessionId, settle])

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

  const archived =
    sessionId != null &&
    sessions?.some((item) => item.session_id === sessionId && item.archived_at) === true
  const blocked = history?.status === 'blocked' || history?.status === 'save_failed' || archived
  const generating = pending?.live === true
  const draftRunning = draftRun?.live === true || draftStreamRef.current != null
  const draftActionDisabled = draftBusy !== null
  const continueDisabled =
    draftActionDisabled || generating || sending || settling || draftRunning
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
  }, [rows, draftRun?.text, sessionId])

  const onKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    // An open model menu owns the keyboard until it closes.
    if (modelMenuOpen) return
    // Enter sends; Shift+Enter is a new line; an input method's Enter confirms candidates.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (!generating && !blocked && !sending && !draftRunning) void send()
    }
  }

  const reload = () => sessionId && void loadHistory(sessionId)

  const chooseModel = useCallback(
    async (selection: Selection, model: Model) => {
      if (modelSwitching) return
      const ref = modelRef(model)
      const key = selectionKey(selection)
      if (key === activeSelectionKey && ref === selectionRef(selection)) {
        setModelMenuOpen(false)
        return
      }
      setModelSwitching(true)
      try {
        let targetSessionId = sessionId
        if (!targetSessionId) {
          targetSessionId = (await createSession()).session_id
          setSessionId(targetSessionId)
        }
        const updated = await setSelection({
          cli_key: selection.cli_key,
          binding_id: selection.binding_id,
          model_ref: ref,
          session_id: targetSessionId,
        })
        const savedRef = updated?.model_ref || ref
        setSelections((previous) =>
          previous.map((item) =>
            selectionKey(item) === key ? { ...item, model_ref: savedRef } : item,
          ),
        )
        setActiveSelectionKey(key)
        setModelMenuOpen(false)
      } catch (error) {
        // Only the backend message is shown; no request payload is echoed.
        setNotice({
          tone: 'error',
          text: error instanceof Error ? error.message : '切换模型失败',
        })
      } finally {
        setModelSwitching(false)
      }
    },
    [activeSelectionKey, modelSwitching, sessionId],
  )

  const activeSelection =
    selections.find((item) => selectionKey(item) === activeSelectionKey) ?? selections[0] ?? null
  const currentRef = activeSelection ? selectionRef(activeSelection) : ''
  const currentModel = activeSelection ? selectedModel(activeSelection) : null
  const currentLabel = currentModel ? modelLabel(currentModel) : currentRef
  const selectedRef = currentModel ? modelRef(currentModel) : currentRef
  const query = modelSearch.trim().toLowerCase()
  const visibleGroups = selections
    .map((selection) => ({
      selection,
      models: selection.models.filter((model) =>
        `${model.call_name} ${model.call_id} ${model.display_name}`.toLowerCase().includes(query),
      ),
    }))
    .filter((group) => group.models.length > 0)

  const openTrace = useCallback(
    (runId: string) => {
      if (!sessionId) return
      setTraceTarget({ sessionId, runId })
    },
    [sessionId],
  )

  return (
    <>
      <section className="threads" aria-label="Agent 与对话列表">
        <ul className="thread-list cv-scrollbar-thin">
          <li className="thread thread--super">
            <span className="agent-avatar" aria-hidden="true">✦</span>
            <span className="thread__name">SuperAgent</span>
            <span className="thread__shared">默认 Agent</span>
          </li>
          <li className="thread-group thread-group--sessions">
            <span>对话</span>
            <div className="cv-segmented chat-session-scope" role="group" aria-label="对话列表范围">
              <button
                type="button"
                className={`cv-segmented__item${sessionScope === 'active' ? ' cv-segmented__item--active' : ''}`}
                aria-pressed={sessionScope === 'active'}
                onClick={() => switchSessionScope('active')}
              >
                进行
              </button>
              <button
                type="button"
                className={`cv-segmented__item${sessionScope === 'archived' ? ' cv-segmented__item--active' : ''}`}
                aria-pressed={sessionScope === 'archived'}
                onClick={() => switchSessionScope('archived')}
              >
                已归档
              </button>
            </div>
          </li>
          {sessions?.map((item) => {
            const active = item.session_id === sessionId
            const menuOpen = menuSessionId === item.session_id
            const renaming = renamingId === item.session_id
            const running = item.status === 'running'
            return (
              <li
                className={`chat-session-row${active ? ' is-active' : ''}${menuOpen ? ' has-menu' : ''}${renaming ? ' is-renaming' : ''}`}
                key={item.session_id}
                data-session-menu
              >
                {renaming ? (
                  <form
                    className="chat-session__rename"
                    onSubmit={(event) => {
                      event.preventDefault()
                      void saveRename(item)
                    }}
                  >
                    <span className="cv-field__control">
                      <input
                        className="cv-input"
                        autoFocus
                        maxLength={120}
                        value={renameDraft}
                        aria-label="对话标题"
                        onChange={(event) => setRenameDraft(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Escape') {
                            event.preventDefault()
                            setRenamingId(null)
                          }
                        }}
                      />
                      <button
                        className="cv-icon-button"
                        type="submit"
                        aria-label="保存标题"
                        title="保存标题"
                        disabled={busySessionId === item.session_id}
                      >
                        <svg
                          aria-hidden="true"
                          width="16"
                          height="16"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        >
                          <path d="M5 12l4 4L19 6" />
                        </svg>
                      </button>
                      <button
                        className="cv-icon-button"
                        type="button"
                        aria-label="取消重命名"
                        title="取消重命名"
                        onClick={() => setRenamingId(null)}
                      >
                        <svg
                          aria-hidden="true"
                          width="16"
                          height="16"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        >
                          <path d="M6 6l12 12M18 6L6 18" />
                        </svg>
                      </button>
                    </span>
                  </form>
                ) : (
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
                )}
                <div className="chat-session__actions">
                  <button
                    className={`cv-icon-button chat-session__more${menuOpen ? ' is-open' : ''}`}
                    type="button"
                    aria-label={`更多操作：${item.title}`}
                    title="更多操作"
                    aria-haspopup="menu"
                    aria-expanded={menuOpen}
                    disabled={busySessionId === item.session_id}
                    onClick={() => setMenuSessionId(menuOpen ? null : item.session_id)}
                  >
                    <svg aria-hidden="true" width="18" height="6" viewBox="0 0 24 6">
                      <circle cx="3" cy="3" r="1.7" fill="currentColor" />
                      <circle cx="9" cy="3" r="1.7" fill="currentColor" />
                      <circle cx="15" cy="3" r="1.7" fill="currentColor" />
                      <circle cx="21" cy="3" r="1.7" fill="currentColor" />
                    </svg>
                  </button>
                  {menuOpen && (
                    <div
                      className="cv-menu chat-session__menu"
                      role="menu"
                      aria-label={`${item.title} 操作`}
                    >
                      <button
                        className="cv-menu-item"
                        type="button"
                        role="menuitem"
                        onClick={() => beginRename(item)}
                      >
                        重命名
                      </button>
                      <button
                        className="cv-menu-item"
                        type="button"
                        role="menuitem"
                        disabled={running}
                        onClick={() =>
                          void changeArchive(item, sessionScope === 'archived' ? false : true)
                        }
                      >
                        {sessionScope === 'archived' ? '取消归档' : '归档'}
                      </button>
                      <button
                        className="cv-menu-item chat-session__menu-item--danger"
                        type="button"
                        role="menuitem"
                        disabled={running}
                        onClick={() => {
                          setDeleteTarget(item)
                          setMenuSessionId(null)
                        }}
                      >
                        删除
                      </button>
                    </div>
                  )}
                </div>
              </li>
            )
          })}
          {sessions === null && <li className="thread-empty">正在加载对话…</li>}
          {sessions?.length === 0 && (
            <li className="thread-empty">
              {sessionScope === 'archived' ? '还没有归档的对话' : '还没有对话，发一条消息开始'}
            </li>
          )}
        </ul>
        <button
          className="new-chat"
          type="button"
          onClick={() => {
            if (sessionScope === 'archived') switchSessionScope('active')
            else startNewChat()
          }}
        >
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
          {taskDrafts.length > 0 && (
            <section className="task-drafts" aria-label="任务草案">
              <div className="task-drafts__head">
                <h2 className="task-drafts__title">任务草案</h2>
                <span className="cv-status cv-status--info" role="status">
                  <span className="cv-status__dot" aria-hidden="true" />
                  <span className="cv-status__label">
                    共 <span className="cv-mono">{taskDrafts.length}</span> 项 · 来自服务端
                  </span>
                </span>
              </div>
              <div className="task-drafts__list cv-scrollbar-thin">
                {taskDrafts.map((item) => (
                  <DraftCard
                    key={item.draft_id}
                    draft={item}
                    busyAction={draftBusy?.draftId === item.draft_id ? draftBusy.action : null}
                    actionsDisabled={draftActionDisabled}
                    continueDisabled={continueDisabled}
                    onConfirm={() => void handleDraftAction(item, 'confirm')}
                    onCancel={() => void handleDraftAction(item, 'cancel')}
                    onContinue={() => void startDraftContinue(item)}
                    onOpenTask={onOpenTask}
                  />
                ))}
              </div>
            </section>
          )}
          {draftRun && <DraftRunMessage run={draftRun} />}
          {rows.length === 0 && taskDrafts.length === 0 && !draftRun ? (
            <div className="demo-welcome">
              <h1>你想完成什么工作？</h1>
              <p>消息会交给默认 Agent 执行，回复实时显示。当前使用测试 CLI，返回的是测试数据；资料上传与 Agent 选择后续实现。</p>
            </div>
          ) : (
            rows.map((row) => (
              <MessageRow
                key={row.kind === 'history' ? row.message.message_id : `pending-${row.pending.key}`}
                row={row}
                onOpenTrace={openTrace}
              />
            ))
          )}
        </div>

        <form
          className="composer"
          onSubmit={(event) => {
            event.preventDefault()
            if (modelMenuOpen) return
            if (generating) void stop()
            else if (!draftRunning) void send()
          }}
        >
          <textarea
            className="composer__input"
            rows={2}
            value={draft}
            disabled={blocked || draftRunning}
            placeholder={
              archived
                ? '已归档对话，取消归档后可继续发送'
                : blocked
                  ? '这个对话已暂停发送，请新建对话'
                  : draftRunning
                    ? '任务草案正在继续创建，请等待本轮结束'
                    : '描述你想完成的工作'
            }
            aria-label="消息内容"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="composer__row">
            <span className="composer__hint">
              {archived
                ? '已归档 · 取消归档后可继续发送'
                : draftRunning
                  ? '草案继续创建中 · 本轮结束后可发送消息'
                  : generating
                    ? '生成中 · Enter 换行，点击按钮停止'
                    : 'Enter 发送 · Shift+Enter 换行'}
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
              {activeSelection && (
                <div className="composer__model-picker" data-model-picker>
                  <button
                    className="cv-button cv-button--sm cv-button--ghost"
                    type="button"
                    aria-label="选择模型"
                    aria-haspopup="listbox"
                    aria-expanded={modelMenuOpen}
                    title={`${activeSelection.cli_label} · ${activeSelection.provider_name}`}
                    onClick={() => {
                      setModelMenuOpen((open) => !open)
                      setModelSearch('')
                    }}
                  >
                    <span className="composer__model-icon" aria-hidden="true">◇</span>
                    <span className="composer__model-name">{currentLabel}</span>
                    <span aria-hidden="true">▾</span>
                  </button>
                  {modelMenuOpen && (
                    <div
                      className="cv-menu cv-scrollbar-thin composer__model-menu"
                      role="listbox"
                      aria-label="选择模型"
                    >
                      <div className="composer__model-search">
                        <input
                          ref={modelSearchRef}
                          className="cv-input"
                          type="search"
                          value={modelSearch}
                          placeholder="搜索模型..."
                          aria-label="搜索模型"
                          onChange={(event) => setModelSearch(event.target.value)}
                          onKeyDown={(event) => {
                            if (event.key === 'Enter') event.preventDefault()
                          }}
                        />
                      </div>
                      <div className="composer__model-options">
                        {visibleGroups.length === 0 ? (
                          <span className="composer__model-empty">没有匹配的模型</span>
                        ) : (
                          visibleGroups.map(({ selection, models }) => (
                            <div className="composer__model-group" key={selectionKey(selection)}>
                              <div className="composer__model-group-label">
                                {selection.cli_label} · {selection.provider_name}
                              </div>
                              {models.map((model) => {
                                const ref = modelRef(model)
                                const selected =
                                  selectionKey(selection) === selectionKey(activeSelection) &&
                                  ref === selectedRef
                                return (
                                  <button
                                    key={ref || model.call_name}
                                    className={`cv-menu-item ${selected ? 'cv-menu-item--selected' : ''}`}
                                    type="button"
                                    role="option"
                                    aria-selected={selected}
                                    disabled={modelSwitching}
                                    onClick={() => void chooseModel(selection, model)}
                                  >
                                    <span className="cv-mono">{ref}</span>
                                    <span className="composer__model-meta">
                                      {model.display_name && <span>{model.display_name}</span>}
                                      {model.capabilities.includes('reasoning') && <span>推理</span>}
                                      {model.context_size != null && (
                                        <span>{model.context_size} 上下文</span>
                                      )}
                                      {selected && <span aria-hidden="true">✓</span>}
                                    </span>
                                  </button>
                                )
                              })}
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  )}
                </div>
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
                  disabled={blocked || sending || draftRunning || !draft.trim()}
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
          <p className="demo-muted">Skill 管理在管理页，运行时加载将在后续课程实现。</p>
        </section>
      </aside>

      {traceTarget && (
        <TracePanel
          sessionId={traceTarget.sessionId}
          runId={traceTarget.runId}
          onClose={() => setTraceTarget(null)}
        />
      )}

      {deleteTarget && (
        <div
          className="cv-dialog__overlay"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setDeleteTarget(null)
          }}
        >
          <div
            className="cv-dialog cv-dialog--sm"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-session-title"
          >
            <div className="cv-dialog__header">
              <h2 className="cv-dialog__title" id="delete-session-title">
                删除对话
              </h2>
              <p className="cv-dialog__description">
                删除后「{deleteTarget.title}」会从列表消失。此操作不可在界面上撤销。
              </p>
            </div>
            <div className="cv-dialog__footer">
              <button
                className="cv-button cv-button--sm cv-button--ghost"
                type="button"
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                className="cv-button cv-button--sm cv-button--danger"
                type="button"
                disabled={busySessionId === deleteTarget.session_id}
                onClick={() => void confirmDelete()}
              >
                删除
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}

const DRAFT_STATUS_META: Record<TaskDraftStatus, { label: string; tone: string }> = {
  pending: { label: '待确认', tone: 'cv-status--info' },
  confirmed: { label: '已确认', tone: 'cv-status--info' },
  consumed: { label: '已创建任务', tone: 'cv-status--success' },
  cancelled: { label: '已取消', tone: 'cv-status--danger' },
  expired: { label: '已过期', tone: 'cv-status--warning' },
}

function DraftCard({
  draft,
  busyAction,
  actionsDisabled,
  continueDisabled,
  onConfirm,
  onCancel,
  onContinue,
  onOpenTask,
}: {
  draft: TaskDraft
  busyAction: DraftAction | null
  actionsDisabled: boolean
  continueDisabled: boolean
  onConfirm: () => void
  onCancel: () => void
  onContinue: () => void
  onOpenTask?: (taskId: string) => void
}) {
  const meta = DRAFT_STATUS_META[draft.status] ?? { label: draft.status, tone: 'cv-status--info' }
  const busy = busyAction !== null
  const disabled = actionsDisabled || busy
  return (
    <article className={`task-draft task-draft--${draft.status}`} aria-busy={busy}>
      <header className="task-draft__head">
        <strong className="task-draft__title">{draft.title}</strong>
        <span className={`cv-status ${meta.tone}`} role="status">
          <span className="cv-status__dot" aria-hidden="true" />
          <span className="cv-status__label">{meta.label}</span>
        </span>
      </header>
      {draft.status === 'pending' && (
        <>
          <p className="task-draft__goal">{draft.goal}</p>
          <div className="task-draft__section">
            <span className="cv-field__label">验收要求</span>
            {draft.acceptance_criteria.length > 0 ? (
              <ol className="task-draft__criteria">
                {draft.acceptance_criteria.map((item, index) => (
                  <li key={`${index}-${item}`}>{item}</li>
                ))}
              </ol>
            ) : (
              <p className="task-draft__hint">未给出验收要求</p>
            )}
          </div>
        </>
      )}
      <div className="task-draft__meta">
        <span>
          输入模板 <span className="cv-mono">{draft.input_template_id ?? '未指定'}</span>
        </span>
        <span>
          到期 <span className="cv-mono">{formatStamp(draft.expires_at)}</span>
        </span>
        <span>
          草案 <span className="cv-mono">{draft.draft_id}</span>
        </span>
      </div>
      {draft.status === 'pending' && (
        <div className="task-draft__actions">
          <button
            className="cv-button cv-button--sm cv-button--secondary"
            type="button"
            disabled={disabled}
            onClick={onConfirm}
          >
            确认创建
          </button>
          <button
            className="cv-button cv-button--sm cv-button--ghost"
            type="button"
            disabled={disabled}
            onClick={onCancel}
          >
            取消
          </button>
          {busyAction && (
            <span className="task-draft__busy">
              {busyAction === 'confirm' ? '正在确认…' : busyAction === 'cancel' ? '正在取消…' : '正在继续创建…'}
            </span>
          )}
        </div>
      )}
      {draft.status === 'confirmed' &&
        (draft.task_id ? (
          <button
            className="cv-button cv-button--sm cv-button--secondary"
            type="button"
            disabled={!onOpenTask}
            onClick={() => onOpenTask?.(draft.task_id!)}
          >
            打开任务 <span className="cv-mono">{draft.task_id}</span>
          </button>
        ) : (
          <div className="task-draft__actions">
            <span className="task-draft__hint">已确认，尚未创建</span>
            <button
              className="cv-button cv-button--sm cv-button--secondary"
              type="button"
              disabled={continueDisabled || busy}
              onClick={onContinue}
            >
              继续创建
            </button>
            {busyAction === 'continue' && <span className="task-draft__busy">正在继续创建…</span>}
          </div>
        ))}
      {draft.status === 'consumed' &&
        (draft.task_id ? (
          <button
            className="cv-button cv-button--sm cv-button--secondary"
            type="button"
            disabled={!onOpenTask}
            onClick={() => onOpenTask?.(draft.task_id!)}
          >
            打开任务 <span className="cv-mono">{draft.task_id}</span>
          </button>
        ) : (
          <p className="task-draft__hint">任务已创建，但服务端未返回任务标识。</p>
        ))}
      {(draft.status === 'cancelled' || draft.status === 'expired') && (
        <p className="task-draft__hint">未创建任务，无需继续操作。</p>
      )}
    </article>
  )
}

function DraftRunMessage({ run }: { run: DraftRun }) {
  return (
    <>
      <div className="msg msg--user">
        <div className="bubble">继续创建任务：{run.title}</div>
      </div>
      <AssistantBubble
        text={run.text}
        status={run.phase}
        truncated={run.truncated}
        error={run.error}
        usage={run.usage}
        unsaved={run.unsaved}
        runId={run.runId}
        finalStatus={run.finalStatus}
      />
    </>
  )
}

function MessageRow({
  row,
  onOpenTrace,
}: {
  row: Row
  onOpenTrace: (runId: string) => void
}) {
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
        runId={message.run_id}
        onOpenTrace={onOpenTrace}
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
        runId={pending.runId}
        onOpenTrace={onOpenTrace}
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
  runId,
  finalStatus = null,
  onOpenTrace,
}: {
  text: string
  status: string | null
  truncated: boolean
  error: ChatError | null
  usage: Usage | null
  time?: string
  unsaved?: boolean
  disconnected?: boolean
  runId?: string | null
  finalStatus?: string | null
  onOpenTrace?: (runId: string) => void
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
  if (finalStatus && finalStatus !== 'succeeded') {
    chips.push({
      text: `运行结束 · ${finalStatus}`,
      emphasis: failed || finalStatus === 'failed' || finalStatus === 'timed_out',
    })
  }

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
        {runId && onOpenTrace && (
          <div className="chat-meta chat-meta--actions">
            <button
              className="cv-button cv-button--sm cv-button--ghost"
              type="button"
              onClick={() => onOpenTrace(runId)}
            >
              查看 Trace
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

const TRACE_STATUS_TONE: Record<string, string> = {
  pending: 'cv-status--info',
  running: 'cv-status--info cv-status--processing',
  succeeded: 'cv-status--success',
  failed: 'cv-status--danger',
  cancelled: 'cv-status--warning',
  timed_out: 'cv-status--warning',
}

const TRACE_STATUS_LABEL: Record<string, string> = {
  pending: '待运行',
  running: '运行中',
  succeeded: '成功',
  failed: '失败',
  cancelled: '已停止',
  timed_out: '超时',
}

const TRACE_EVENT_LABEL: Record<string, string> = {
  'system.init': 'CLI 初始化',
  tool_use: '工具调用',
  tool_result: '工具结果',
  result: '运行结果',
  output: '输出分片',
  usage: '用量上报',
  'runtime.started': '运行开始',
  'runtime.error': '运行错误',
  'runtime.finished': '运行结束',
}

function asText(value: unknown): string | null {
  if (typeof value === 'string' && value) return value
  if (typeof value === 'number') return String(value)
  return null
}

function formatStamp(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function traceEventLabel(event: TraceEvent): string {
  return TRACE_EVENT_LABEL[event.kind ?? event.type] ?? event.type
}

function traceEventTone(event: TraceEvent): string {
  const kind = event.kind ?? event.type
  if (kind === 'runtime.error' || event.is_error || event.error_category) return 'danger'
  if (kind === 'runtime.finished' || kind === 'result') return 'success'
  if (kind === 'tool_use' || kind === 'tool_result') return 'primary'
  if (kind === 'usage' || kind === 'output' || kind === 'runtime.started') return 'info'
  return 'warning'
}

function TraceMeta({
  label,
  value,
  mono = false,
}: {
  label: string
  value: string | null | undefined
  mono?: boolean
}) {
  return (
    <div className="trace-panel__meta-row">
      <span>{label}</span>
      <span className={mono ? 'cv-mono' : undefined}>{value || '—'}</span>
    </div>
  )
}

function TracePanel({
  sessionId,
  runId,
  onClose,
}: {
  sessionId: string
  runId: string
  onClose: () => void
}) {
  const [trace, setTrace] = useState<RunTrace | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    let alive = true
    setLoading(true)
    setError(null)
    setTrace(null)
    void (async () => {
      try {
        const data = await fetchTrace(sessionId, runId, controller.signal)
        if (alive) setTrace(data)
      } catch (failure) {
        if (alive && !controller.signal.aborted) setError(describeError(failure))
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
      controller.abort()
    }
  }, [sessionId, runId])

  const events = trace?.events ?? []
  const toolCalls = events.filter((event) => event.kind === 'tool_use')
  const results = new Map<string, TraceEvent>()
  for (const event of events) {
    if (event.kind !== 'tool_result') continue
    const id = asText(event.call_tool_id)
    if (id && !results.has(id)) results.set(id, event)
  }
  const usage = trace?.usage ? usageLines(trace.usage) : []
  const tone = TRACE_STATUS_TONE[trace?.status ?? ''] ?? 'cv-status--info'

  return (
    <aside className="trace-panel" role="dialog" aria-label="调用路径 Trace">
      <header className="trace-panel__header">
        <div className="trace-panel__heading">
          <h2>调用路径 Trace</h2>
          <span className="cv-mono trace-panel__run-id">{runId}</span>
        </div>
        <button
          className="cv-icon-button"
          type="button"
          aria-label="关闭 Trace"
          title="关闭 Trace"
          onClick={onClose}
        >
          <svg
            aria-hidden="true"
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M6 6l12 12M18 6L6 18" />
          </svg>
        </button>
      </header>

      <div className="trace-panel__body cv-scrollbar-thin">
        {loading && <p className="trace-panel__hint">正在加载 Trace…</p>}
        {error && <p className="trace-panel__notice">无法加载 Trace：{error}</p>}
        {trace && (
          <>
            <section className="trace-panel__section">
              <h3>运行信息</h3>
              <span className={`cv-status ${tone}`} role="status">
                <span className="cv-status__dot" aria-hidden="true" />
                <span className="cv-status__label">
                  {TRACE_STATUS_LABEL[trace.status] ?? trace.status}
                </span>
              </span>
              {trace.error && (
                <p className="trace-panel__notice">
                  {trace.error.message} [{trace.error.code}]
                </p>
              )}
              <div className="trace-panel__meta">
                <TraceMeta label="请求标识" value={trace.request_id} mono />
                <TraceMeta label="运行标识" value={trace.run_id} mono />
                <TraceMeta label="Runtime 运行标识" value={trace.runtime_run_id} mono />
                <TraceMeta label="CLI 会话标识" value={trace.context.cli_session_id} mono />
                <TraceMeta label="适配器" value={trace.context.adapter} />
                <TraceMeta label="执行环境" value={trace.context.environment} />
                <TraceMeta label="模型" value={trace.context.model} mono />
                <TraceMeta label="权限模式" value={trace.context.permission_mode} mono />
                <TraceMeta label="工作区" value={trace.context.workspace_ref} mono />
                <TraceMeta label="提交时间" value={formatStamp(trace.timestamps.submitted_at)} mono />
                <TraceMeta label="开始时间" value={formatStamp(trace.timestamps.started_at)} mono />
                <TraceMeta label="结束时间" value={formatStamp(trace.timestamps.ended_at)} mono />
              </div>
            </section>

            <section className="trace-panel__section">
              <h3>工具调用</h3>
              {toolCalls.length === 0 ? (
                <p className="trace-panel__hint">本次运行未上报工具调用。</p>
              ) : (
                <ul className="trace-panel__tools">
                  {toolCalls.map((call) => {
                    const id = asText(call.tool_id) ?? asText(call.call_tool_id) ?? ''
                    const result = results.get(id)
                    return (
                      <li className="trace-panel__tool" key={`${call.sequence}-${id}`}>
                        <div className="trace-panel__tool-head">
                          <strong>{asText(call.tool_name) ?? '未知工具'}</strong>
                          <span className="cv-mono">{id || '—'}</span>
                        </div>
                        <div className="trace-panel__tool-detail">
                          <span>阶段 {asText(call.tool_phase) ?? 'request'}</span>
                          <span>
                            输入字段 {call.input_keys?.length ? call.input_keys.join(', ') : '未上报'}
                          </span>
                          <span>输入 {call.input_bytes ?? 0} B</span>
                          {result ? (
                            <span>
                              输出 {result.output_bytes ?? 0} B
                              {result.is_error ? ' · 报告错误' : ''}
                            </span>
                          ) : (
                            <span>结果未上报</span>
                          )}
                        </div>
                      </li>
                    )
                  })}
                </ul>
              )}
            </section>

            {usage.length > 0 && (
              <section className="trace-panel__section">
                <h3>用量</h3>
                <div className="trace-panel__usage">
                  {usage.map((line) => (
                    <div key={line.label}>
                      <span>{line.label}</span>
                      <span className="cv-mono">
                        {line.value ?? line.note ?? '未提供'}
                      </span>
                    </div>
                  ))}
                </div>
              </section>
            )}

            <section className="trace-panel__section">
              <h3>时间线</h3>
              {events.length === 0 ? (
                <p className="trace-panel__hint">本次运行没有时间线事件。</p>
              ) : (
                <ol className="trace-graph cv-scrollbar-thin" aria-label="运行时间线">
                  {events.map((event) => (
                    <li
                      key={`${event.sequence}-${event.type}`}
                      className={`trace-graph__node trace-graph__node--${traceEventTone(event)}`}
                      aria-label={traceEventLabel(event)}
                    />
                  ))}
                </ol>
              )}
            </section>

            <p className="trace-panel__hint">
              仅记录结构化运行元数据；工具原始输入、输出和模型上下文正文不会保存或展示。
            </p>
          </>
        )}
      </div>
    </aside>
  )
}
