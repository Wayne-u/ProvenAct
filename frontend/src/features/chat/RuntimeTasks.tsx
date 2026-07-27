import { Ban, Download, LoaderCircle, SquareTerminal } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cancelRuntimeTask, getRuntimeTasks } from '../../shared/api'
import type { RuntimeTask } from '../../shared/types'

const activeStatuses = new Set(['queued', 'running'])
const labels: Record<RuntimeTask['status'], string> = {
  queued: '等待执行',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
  canceled: '已取消',
  interrupted: '已中断',
}

function duration(task: RuntimeTask) {
  if (task.elapsed_ms !== null) return `${(task.elapsed_ms / 1000).toFixed(1)} 秒`
  if (!task.started_at) return ''
  const end = task.finished_at ? Date.parse(task.finished_at) : Date.now()
  return `${Math.max(0, (end - Date.parse(task.started_at)) / 1000).toFixed(1)} 秒`
}

export function RuntimeTasks({
  runId,
  enabled,
  runActive,
}: {
  runId: string
  enabled: boolean
  runActive: boolean
}) {
  const [tasks, setTasks] = useState<RuntimeTask[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')

  const refresh = useCallback(() => getRuntimeTasks(runId)
    .then((items) => { setTasks(items); setLoaded(true); setError('') })
    .catch((reason: Error) => { setLoaded(true); setError(reason.message) }), [runId])

  useEffect(() => {
    if (!enabled) return
    void refresh()
  }, [enabled, refresh])

  const hasActiveTask = tasks.some((task) => activeStatuses.has(task.status))
  useEffect(() => {
    if (!enabled || (!runActive && !hasActiveTask)) return
    const timer = window.setInterval(() => { void refresh() }, 1000)
    return () => window.clearInterval(timer)
  }, [enabled, hasActiveTask, refresh, runActive])

  const cancel = (task: RuntimeTask) => {
    void cancelRuntimeTask(runId, task.id)
      .then((updated) => setTasks((current) => current.map((item) => (
        item.id === updated.id ? updated : item
      ))))
      .catch((reason: Error) => setError(reason.message))
  }

  if (!enabled || (loaded && !tasks.length && !error)) return null
  return (
    <section className="runtime-tasks" aria-label="后台任务">
      <header><SquareTerminal size={13} /><strong>后台任务</strong><small>{tasks.length}</small></header>
      {error && <p role="alert">{error}</p>}
      {tasks.map((task) => {
        const active = activeStatuses.has(task.status)
        return (
          <article key={task.id} className={`runtime-task ${task.status}`}>
            <div>
              {active && <LoaderCircle className="spin" size={12} />}
              <strong>Shell</strong>
              <span>{labels[task.status]}</span>
              {task.shell_version && <small>PowerShell {task.shell_version}</small>}
              {duration(task) && <small>{duration(task)}</small>}
            </div>
            {task.error && <p>{task.error}</p>}
            <footer>
              {task.artifact_available && (
                <a href={`/api/runs/${runId}/tasks/${task.id}/output`} download>
                  <Download size={12} />完整输出
                </a>
              )}
              {active && (
                <button type="button" onClick={() => cancel(task)}>
                  <Ban size={12} />取消
                </button>
              )}
            </footer>
          </article>
        )
      })}
    </section>
  )
}
