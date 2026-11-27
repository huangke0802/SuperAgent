import { useCallback, useEffect, useState } from 'react'
import { describeError, listArtifacts, listTasks, type Task, type TaskArtifact } from '../api/tasks'

const TERMINAL = new Set(['succeeded', 'failed', 'cancelled', 'interrupted'])
const POLL_MS = 3000

type Row = { task: Task; artifacts: TaskArtifact[] }

export function DeliverablesView({ onOpenTask }: { onOpenTask: (taskId: string) => void }) {
  const [rows, setRows] = useState<Row[]>([])
  const [error, setError] = useState<string | null>(null)
  const [hidden, setHidden] = useState(document.hidden)

  useEffect(() => {
    const onVisibility = () => setHidden(document.hidden)
    document.addEventListener('visibilitychange', onVisibility)
    return () => document.removeEventListener('visibilitychange', onVisibility)
  }, [])

  const refresh = useCallback(async () => {
    try {
      const tasks = (await listTasks()).filter((task) => TERMINAL.has(task.status))
      const found = await Promise.all(
        tasks.map(async (task) => ({ task, artifacts: await listArtifacts(task.task_id) })),
      )
      const withFiles = found.filter((row) => row.artifacts.length > 0)
      setRows(withFiles)
      setError(null)
    } catch (cause) {
      setError(describeError(cause))
    }
  }, [])

  useEffect(() => {
    void refresh()
    if (hidden) return
    const timer = window.setInterval(() => void refresh(), POLL_MS)
    return () => window.clearInterval(timer)
  }, [hidden, refresh])

  return (
    <section className="tasks" aria-label="工作成果">
      <header className="tasks__head">
        <div>
          <h1 className="tasks__title">工作成果</h1>
          <p className="tasks__sub">
            只列出任务实际登记的文件。当前文件由 Mock 测试 CLI 生成，不代表真实业务交付。
          </p>
        </div>
        <button className="cv-button cv-button--ghost" type="button" onClick={() => void refresh()}>
          刷新
        </button>
      </header>
      {error && <p className="cv-alert cv-alert--danger" role="alert">{error} · 保留上次结果</p>}
      {rows.length === 0 && !error && (
        <p className="demo-muted">还没有登记的文件。任务运行结束后，结果目录里的真实文件才会出现在这里。</p>
      )}
      <div className="tasks__grid">
        <div className="cv-table-wrap">
          <table className="cv-table">
            <thead>
              <tr>
                <th>任务</th>
                <th>文件</th>
                <th>类型</th>
                <th>大小</th>
                <th>下载</th>
              </tr>
            </thead>
            <tbody>
              {rows.flatMap((row) =>
                row.artifacts.map((artifact) => (
                  <tr key={artifact.artifact_id}>
                    <td>
                      <button className="cv-button cv-button--sm cv-button--ghost" type="button" onClick={() => onOpenTask(row.task.task_id)}>
                        {row.task.title}
                      </button>
                    </td>
                    <td>{artifact.name}</td>
                    <td><span className="cv-tag cv-tag--neutral">{artifact.type}</span></td>
                    <td className="cv-mono">{artifact.size} B</td>
                    <td>
                      <a className="cv-button cv-button--sm cv-button--ghost" href={artifact.download_url} download>
                        下载
                      </a>
                    </td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}
