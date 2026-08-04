import { Ban, ChevronDown, Clock3, LoaderCircle, SquareTerminal, Terminal } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import {
  ApiError,
  getConversationTaskOutput,
  getConversationTasks,
  stopConversationTask,
} from '../../shared/api'
import { apiTimestamp } from '../../shared/time'
import type { RuntimeTask, RuntimeTaskOutput } from '../../shared/types'
import './taskDetails.css'

const activeStatuses = new Set<RuntimeTask['status']>(['queued', 'running', 'canceling'])
const stoppableStatuses = new Set<RuntimeTask['status']>(['queued', 'running'])
const statusLabels: Record<RuntimeTask['status'], string> = {
  queued: '等待执行',
  running: '运行中',
  canceling: '正在停止',
  succeeded: '已完成',
  failed: '执行失败',
  canceled: '已停止',
  interrupted: '已中断',
}
const effectLabels: Record<RuntimeTask['effect'], string> = {
  read_only: '只读命令',
  mutating: '修改工作区',
}

function duration(task: RuntimeTask) {
  if (task.elapsed_ms !== null) return `${Math.round(task.elapsed_ms / 1000)} 秒`
  if (!task.started_at) return '尚未开始'
  const end = task.finished_at ? apiTimestamp(task.finished_at) : Date.now()
  return `${Math.max(0, Math.round((end - apiTimestamp(task.started_at)) / 1000))} 秒`
}

function taskKind(task: RuntimeTask) {
  if (task.kind === 'detached_service') return '常驻服务'
  if (task.kind === 'shell_join') return 'Shell 等待任务'
  return 'Shell 任务'
}

function timestamp(value: string | null) {
  return value ? new Date(apiTimestamp(value)).toLocaleString('zh-CN', { hour12: false }) : '—'
}

function exitStatus(task: RuntimeTask) {
  if (task.status === 'queued') return '尚未开始'
  if (task.status === 'running') return '运行中'
  if (task.status === 'canceling') return '正在终止'
  if (task.status === 'canceled') return '用户停止（无正常退出码）'
  if (task.status === 'interrupted') return '服务中断'
  return task.exit_code === null ? '未产生退出码' : `退出码 ${task.exit_code}`
}

function deliveryStatus(task: RuntimeTask) {
  if (activeStatuses.has(task.status) || task.notification_consumed_at) {
    return task.notification_run_id ? '已通知模型' : ''
  }
  return '等待通知模型'
}

function TaskDetails({
  task,
  output,
  outputError,
  confirmingStop,
  stopping,
  onClose,
  onLoadEarlier,
  onConfirmStop,
  onStop,
}: {
  task: RuntimeTask
  output: RuntimeTaskOutput | null
  outputError: string
  confirmingStop: boolean
  stopping: boolean
  onClose: () => void
  onLoadEarlier: () => void
  onConfirmStop: (confirming: boolean) => void
  onStop: () => void
}) {
  const active = activeStatuses.has(task.status)
  const canStop = stoppableStatuses.has(task.status) && !stopping
  const delivery = deliveryStatus(task)
  return (
    <Modal title="后台任务详情" className="task-details-modal" backdropClassName="task-details-backdrop" onClose={onClose}>
      <div className="task-details-summary">
        <span className={`task-status ${task.status}`}>
          {active && <LoaderCircle className="spin" size={13} />}
          {statusLabels[task.status]}
        </span>
        <span>{taskKind(task)}</span>
        <span>{effectLabels[task.effect]}</span>
        {task.pid !== null && <span>PID {task.pid}</span>}
        {delivery && <span>{delivery}</span>}
      </div>

      <section className="task-command-section">
        <header><strong>命令</strong><small>PowerShell {task.shell_version}</small></header>
        <pre><code>{task.command}</code></pre>
      </section>

      <dl className="task-metadata">
        <div><dt>工作目录</dt><dd title={task.cwd}>{task.cwd}</dd></div>
        <div><dt>开始时间</dt><dd>{timestamp(task.started_at)}</dd></div>
        <div><dt>运行时长</dt><dd>{duration(task)}</dd></div>
        <div><dt>退出状态</dt><dd>{exitStatus(task)}</dd></div>
      </dl>

      <section className="task-output-section" aria-label="命令输出">
        <header>
          <div><strong>输出</strong>{active && <small>实时更新</small>}</div>
          {output && !active && output.has_more_before && (
            <button type="button" onClick={onLoadEarlier}>加载更早输出</button>
          )}
        </header>
        <pre>{output?.content || (outputError || (active ? '等待命令输出…' : '该任务没有输出。'))}</pre>
      </section>

      {task.error && <p className="task-error" role="alert">{task.error}</p>}
      {active && <footer className="task-details-actions">
        {confirmingStop ? (
          <div className="task-stop-confirm">
            <span>停止后会终止该命令及其子进程，已有输出会保留。</span>
            <button type="button" onClick={() => onConfirmStop(false)}>继续运行</button>
            <button className="danger" type="button" onClick={onStop}>确认停止</button>
          </div>
        ) : (
          <button
            className="danger"
            type="button"
            disabled={!canStop}
            onClick={() => onConfirmStop(true)}
          >
            {stopping || task.status === 'canceling'
              ? <><LoaderCircle className="spin" size={14} />正在停止</>
              : <><Ban size={14} />停止任务</>}
          </button>
        )}
      </footer>}
    </Modal>
  )
}

export function ConversationTasks({ conversationId }: { conversationId: string }) {
  const [tasks, setTasks] = useState<RuntimeTask[]>([])
  const [open, setOpen] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [output, setOutput] = useState<RuntimeTaskOutput | null>(null)
  const [outputError, setOutputError] = useState('')
  const [confirmingStop, setConfirmingStop] = useState(false)
  const [stoppingId, setStoppingId] = useState<string | null>(null)

  const refresh = useCallback(() => getConversationTasks(conversationId)
    .then((items) => { setTasks(items); setLoaded(true); setError('') })
    .catch((reason: Error) => { setLoaded(true); setError(reason.message) }), [conversationId])

  const loadOutput = useCallback((taskId: string, before?: number) => {
    return getConversationTaskOutput(conversationId, taskId, before)
      .then((chunk) => {
        setOutput((current) => before !== undefined && current
          ? { ...chunk, content: chunk.content + current.content, end: current.end, status: current.status }
          : chunk)
        setOutputError('')
      })
      .catch((reason: Error) => {
        if (reason instanceof ApiError && reason.status === 404) {
          setOutput(null)
          setOutputError('')
          return
        }
        setOutputError(reason.message)
      })
  }, [conversationId])

  useEffect(() => {
    setTasks([])
    setLoaded(false)
    setOpen(false)
    setSelectedId(null)
    void refresh()
  }, [refresh])

  const activeCount = tasks.filter((task) => activeStatuses.has(task.status)).length
  useEffect(() => {
    const timer = window.setInterval(() => { void refresh() }, activeCount ? 1500 : 10_000)
    return () => window.clearInterval(timer)
  }, [activeCount, refresh])

  const selectedTask = tasks.find((task) => task.id === selectedId) ?? null
  const selectedActive = selectedTask ? activeStatuses.has(selectedTask.status) : false
  useEffect(() => {
    if (!selectedId) return
    setOutput(null)
    setOutputError('')
    void loadOutput(selectedId)
  }, [loadOutput, selectedId])
  useEffect(() => {
    if (!selectedId || !selectedActive) return
    const timer = window.setInterval(() => { void loadOutput(selectedId) }, 1000)
    return () => window.clearInterval(timer)
  }, [loadOutput, selectedActive, selectedId])

  const stop = () => {
    if (!selectedTask) return
    setConfirmingStop(false)
    setStoppingId(selectedTask.id)
    void stopConversationTask(conversationId, selectedTask.id)
      .then((updated) => {
        setTasks((current) => current.map((item) => item.id === updated.id ? updated : item))
        return loadOutput(updated.id)
      })
      .catch((reason: Error) => { setError(reason.message); setOutputError(reason.message) })
      .finally(() => setStoppingId(null))
  }

  return (
    <div className="conversation-tasks-control">
      <button
        className={`button-link ${activeCount ? 'active' : ''}`}
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        {activeCount ? <LoaderCircle className="spin" size={14} /> : <SquareTerminal size={14} />}
        后台任务{activeCount ? ` ${activeCount}` : ''}
        <ChevronDown size={12} />
      </button>
      {open && (
        <section className="conversation-task-panel" aria-label="当前会话的后台任务">
          <header>
            <div><strong>后台任务</strong><small>仅显示当前会话</small></div>
            <small>{loaded ? `最近 ${tasks.length} 个` : '读取中'}</small>
          </header>
          {error && <p role="alert">{error}</p>}
          {loaded && !tasks.length && !error && <p>当前会话没有后台任务。</p>}
          <div className="conversation-task-list">
            {tasks.map((task) => {
              const active = activeStatuses.has(task.status)
              const delivery = deliveryStatus(task)
              return (
                <button
                  key={task.id}
                  className={`conversation-task-card ${task.status}`}
                  type="button"
                  onClick={() => { setSelectedId(task.id); setConfirmingStop(false) }}
                >
                  <div className="conversation-task-card-head">
                    <span>{active ? <LoaderCircle className="spin" size={13} /> : <Terminal size={13} />}{taskKind(task)}</span>
                    <span className={`task-status ${task.status}`}>{statusLabels[task.status]}</span>
                  </div>
                  <code title={task.command}>{task.command}</code>
                  <div className="conversation-task-card-meta">
                    {task.pid !== null && <span>PID {task.pid}</span>}
                    <span><Clock3 size={11} />{duration(task)}</span>
                    {task.exit_code !== null && <span>退出码 {task.exit_code}</span>}
                    {delivery && <span>{delivery}</span>}
                  </div>
                </button>
              )
            })}
          </div>
        </section>
      )}
      {selectedTask && (
        <TaskDetails
          task={selectedTask}
          output={output}
          outputError={outputError}
          confirmingStop={confirmingStop}
          stopping={stoppingId === selectedTask.id}
          onClose={() => { setSelectedId(null); setConfirmingStop(false) }}
          onLoadEarlier={() => { if (output) void loadOutput(selectedTask.id, output.start) }}
          onConfirmStop={setConfirmingStop}
          onStop={stop}
        />
      )}
    </div>
  )
}
