import { useCallback, useEffect, useState } from 'react'
import { fetchReady } from '../api/health'

type Status = { kind: 'loading' } | { kind: 'ready' } | { kind: 'unavailable' }

export function ServiceStatus() {
  const [status, setStatus] = useState<Status>({ kind: 'loading' })

  const check = useCallback(async (signal?: AbortSignal) => {
    setStatus({ kind: 'loading' })
    try {
      const { response, body } = await fetchReady(signal)
      if (signal?.aborted) return
      if (response.ok && body?.code === 'OK' && body?.data?.database === 'up') {
        setStatus({ kind: 'ready' })
        return
      }
      setStatus({ kind: 'unavailable' })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      setStatus({ kind: 'unavailable' })
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void check(controller.signal)
    return () => controller.abort()
  }, [check])

  const label =
    status.kind === 'ready'
      ? '链接正常'
      : status.kind === 'loading'
        ? '链接检查中…'
        : '链接异常'

  return (
    <section
      className={`service-status service-status--${status.kind}`}
      aria-live="polite"
      aria-label="服务状态"
    >
      <span className="service-status__dot" aria-hidden="true" />
      <div className="service-status__text">
        <strong>{label}</strong>
      </div>
    </section>
  )
}
