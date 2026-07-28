import { Ban, ChevronDown, Download, LoaderCircle, SquareTerminal } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { cancelProjectTask, getProjectTasks } from '../../shared/api'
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

function taskKind(task: RuntimeTask) {
  return task.kind === 'detached_service'
    ? '常驻服务'
    : task.kind === 'shell_join'
      ? 'Shell 等待任务'
      : 'Shell'
}

export function ProjectTasks({ projectId }: { projectId: string }) {
  const [tasks, setTasks] = useState<RuntimeTask[]>([])
  const [open, setOpen] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')

  const refresh = useCallback(() => getProjectTasks(projectId)
    .then((items) => { setTasks(items); setLoaded(true); setError('') })
    .catch((reason: Error) => { setLoaded(true); setError(reason.message) }), [projectId])

  useEffect(() => {
    setTasks([])
    setLoaded(false)
    setOpen(false)
    void refresh()
  }, [refresh])

  const activeCount = tasks.filter((task) => activeStatuses.has(task.status)).length
  useEffect(() => {
    const interval = activeCount ? 1500 : 10_000
    const timer = window.setInterval(() => { void refresh() }, interval)
    return () => window.clearInterval(timer)
  }, [activeCount, refresh])

  const cancel = (task: RuntimeTask) => {
    void cancelProjectTask(projectId, task.id)
      .then((updated) => setTasks((current) => current.map((item) => (
        item.id === updated.id ? updated : item
      ))))
      .catch((reason: Error) => setError(reason.message))
  }

  return (
    <div className="project-tasks-control">
      <button
        className={`button-link ${activeCount ? 'active' : ''}`}
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        {activeCount ? <LoaderCircle className="spin" size={14} /> : <SquareTerminal size={14} />}
        项目任务{activeCount ? ` ${activeCount}` : ''}
        <ChevronDown size={12} />
      </button>
      {open && (
        <section className="project-task-panel" aria-label="项目任务">
          <header>
            <strong>项目任务</strong>
            <small>{loaded ? `最近 ${tasks.length} 个` : '读取中'}</small>
          </header>
          {error && <p role="alert">{error}</p>}
          {loaded && !tasks.length && !error && <p>当前项目没有后台任务。</p>}
          <div className="project-task-list">
            {tasks.map((task) => {
              const active = activeStatuses.has(task.status)
              return (
                <article key={task.id} className={`runtime-task ${task.status}`}>
                  <div>
                    {active && <LoaderCircle className="spin" size={12} />}
                    <strong>{taskKind(task)}</strong>
                    <span>{labels[task.status]}</span>
                    {task.pid && <small>PID {task.pid}</small>}
                    {task.shell_version && <small>PowerShell {task.shell_version}</small>}
                    {duration(task) && <small>{duration(task)}</small>}
                  </div>
                  <Link to={`/projects/${projectId}/chat/${task.conversation_id}`}>
                    {task.conversation_title}
                  </Link>
                  {task.error && <p>{task.error}</p>}
                  <footer>
                    {task.artifact_available && (
                      <a href={`/api/projects/${projectId}/tasks/${task.id}/output`} download>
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
          </div>
        </section>
      )}
    </div>
  )
}
