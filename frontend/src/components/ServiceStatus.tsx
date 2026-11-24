import { useCallback, useEffect, useState } from 'react'
import { fetchReady } from '../api/health'

type Status =
  | { kind: 'loading' }
  | { kind: 'ready'; requestId?: string }
  | { kind: 'unavailable'; detail: string; requestId?: string }

export function ServiceStatus() {
  const [status, setStatus] = useState<Status>({ kind: 'loading' })

  const check = useCallback(async (signal?: AbortSignal) => {
    setStatus({ kind: 'loading' })
    try {
      const { response, body } = await fetchReady(signal)
      if (signal?.aborted) return
      if (response.ok && body?.code === 'OK' && body?.data?.database === 'up') {
        setStatus({ kind: 'ready', requestId: body.request_id })
        return
      }
      setStatus({
        kind: 'unavailable',
        detail: body?.code ? `错误码 ${body.code}` : `HTTP ${response.status}`,
        requestId: body?.request_id,
      })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      setStatus({ kind: 'unavailable', detail: '无法连接后端' })
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void check(controller.signal)
    return () => controller.abort()
  }, [check])

  const label =
    status.kind === 'ready'
      ? '后端就绪'
      : status.kind === 'loading'
        ? '正在检查服务状态'
        : '服务不可用'
  const detail =
    status.kind === 'ready'
      ? '数据库可用 · database: up'
      : status.kind === 'loading'
        ? 'GET /api/v1/health/ready'
        : status.detail

  return (
    <section
      className={`service-status service-status--${status.kind}`}
      aria-live="polite"
      aria-label="服务状态"
    >
      <span className="service-status__dot" aria-hidden="true" />
      <div className="service-status__text">
        <strong>{label}</strong>
        <span>{detail}</span>
        {'requestId' in status && status.requestId && (
          <span className="service-status__id">请求标识 {status.requestId}</span>
        )}
      </div>
      {status.kind === 'loading' ? (
        <span className="service-status__hint">检查中…</span>
      ) : (
        <button
          className="btn service-status__action"
          type="button"
          onClick={() => void check()}
        >
          重试
        </button>
      )}
    </section>
  )
}
