import {useCallback, useEffect, useMemo, useState} from 'react'
import {Box, Text, useWindowSize} from 'ink'

import type {RuntimeTask, RuntimeTaskOutput} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

const activeStatuses = new Set<RuntimeTask['status']>(['queued', 'running', 'canceling'])
const stoppableStatuses = new Set<RuntimeTask['status']>(['queued', 'running'])
const statusLabels: Record<RuntimeTask['status'], string> = {
  queued: '等待执行', running: '运行中', canceling: '正在停止', succeeded: '已完成',
  failed: '执行失败', canceled: '已停止', interrupted: '已中断',
}

function taskKind(task: RuntimeTask): string {
  if (task.kind === 'detached_service') return '常驻服务'
  if (task.kind === 'shell_join') return 'Shell 等待任务'
  return 'Shell 任务'
}

function duration(task: RuntimeTask): string {
  if (task.elapsed_ms !== null) return `${Math.round(task.elapsed_ms / 1000)} 秒`
  if (!task.started_at) return '尚未开始'
  const end = task.finished_at ? Date.parse(task.finished_at) : Date.now()
  return `${Math.round(Math.max(0, end - Date.parse(task.started_at)) / 1000)} 秒`
}

function exitStatus(task: RuntimeTask): string {
  if (task.timed_out) return '超时'
  if (task.status === 'queued') return '尚未开始'
  if (task.status === 'running') return '运行中'
  if (task.status === 'canceling') return '正在终止'
  if (task.status === 'canceled') return '用户停止（无正常退出码）'
  if (task.status === 'interrupted') return '服务中断'
  return task.exit_code === null ? '未产生退出码' : `退出码 ${task.exit_code}`
}

function displayStatus(task: RuntimeTask): string {
  return task.timed_out ? '超时' : statusLabels[task.status]
}

function deliveryStatus(task: RuntimeTask): string {
  if (activeStatuses.has(task.status) || task.notification_consumed_at) {
    return task.notification_run_id ? '已通知模型' : ''
  }
  return '等待通知模型'
}

function statusColor(status: RuntimeTask['status'], theme: Theme): string | undefined {
  if (status === 'succeeded') return theme.success
  if (status === 'failed' || status === 'interrupted') return theme.danger
  if (activeStatuses.has(status)) return theme.accent
  return theme.secondary
}

export function BackgroundTasksPanel({theme, onLoad, onOutput, onStop, onClose}: {
  theme: Theme
  onLoad: () => Promise<RuntimeTask[]>
  onOutput: (taskId: string, before?: number) => Promise<RuntimeTaskOutput>
  onStop: (taskId: string) => Promise<RuntimeTask>
  onClose: () => void
}) {
  const {rows} = useWindowSize()
  const [tasks, setTasks] = useState<RuntimeTask[]>([])
  const [selected, setSelected] = useState(0)
  const [detailId, setDetailId] = useState<string>()
  const [output, setOutput] = useState<RuntimeTaskOutput>()
  const [outputScroll, setOutputScroll] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [confirmingStop, setConfirmingStop] = useState(false)
  const [error, setError] = useState('')
  const refresh = useCallback(() => onLoad().then((items) => {
    setTasks(items); setSelected((value) => Math.min(value, Math.max(0, items.length - 1))); setError('')
  }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setLoading(false)), [onLoad])
  const selectedTask = useMemo(() => tasks.find((task) => task.id === detailId), [detailId, tasks])
  const activeCount = tasks.filter((task) => activeStatuses.has(task.status)).length
  const loadOutput = useCallback((taskId: string, before?: number) => {
    if (before !== undefined) setLoadingEarlier(true)
    return onOutput(taskId, before).then((chunk) => {
      setOutput((current) => before !== undefined && current
        ? {...chunk, content: chunk.content + current.content, end: current.end, status: current.status}
        : chunk)
      setError('')
    }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setLoadingEarlier(false))
  }, [onOutput])

  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => {
    const timer = setInterval(() => { void refresh() }, activeCount ? 1500 : 10_000)
    return () => clearInterval(timer)
  }, [activeCount, refresh])
  useEffect(() => {
    if (!detailId || !selectedTask?.artifact_available) return
    void loadOutput(detailId)
    if (!activeStatuses.has(selectedTask.status)) return
    const timer = setInterval(() => { void loadOutput(detailId) }, 1000)
    return () => clearInterval(timer)
  }, [detailId, loadOutput, selectedTask?.artifact_available, selectedTask?.status])

  const stop = () => {
    if (!selectedTask || !stoppableStatuses.has(selectedTask.status) || stopping) return
    setStopping(true); setConfirmingStop(false); setError('')
    void onStop(selectedTask.id).then((updated) => {
      setTasks((items) => items.map((task) => task.id === updated.id ? updated : task))
      if (updated.artifact_available) void loadOutput(updated.id)
    }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setStopping(false))
  }

  const openDetails = (task: RuntimeTask) => {
    setDetailId(task.id); setOutput(undefined); setOutputScroll(0); setConfirmingStop(false); setError('')
  }
  const visibleCount = Math.max(1, Math.floor((rows - 7) / 4))
  useKeyInput((input, key) => {
    if (key.ctrl && input.toLowerCase() === 'b') { onClose(); return }
    if (confirmingStop) {
      if (key.escape) setConfirmingStop(false)
      else if (key.return) stop()
      return
    }
    if (detailId && selectedTask) {
      const outputLines = output?.content.split(/\r?\n/u).length ?? 1
      const outputRows = Math.max(3, rows - 16)
      const maxScroll = Math.max(0, outputLines - outputRows)
      if (key.escape) { setDetailId(undefined); setOutput(undefined); setError(''); return }
      if (input.toLowerCase() === 's' && stoppableStatuses.has(selectedTask.status)) { setConfirmingStop(true); return }
      if (input.toLowerCase() === 'l' && output?.has_more_before && !loadingEarlier) { void loadOutput(detailId, output.start); return }
      if (key.upArrow) { setOutputScroll((value) => Math.min(maxScroll, value + 1)); return }
      if (key.downArrow) { setOutputScroll((value) => Math.max(0, value - 1)); return }
      if (key.pageUp) { setOutputScroll((value) => Math.min(maxScroll, value + outputRows)); return }
      if (key.pageDown) { setOutputScroll((value) => Math.max(0, value - outputRows)); return }
      if (key.home) { setOutputScroll(maxScroll); return }
      if (key.end) { setOutputScroll(0); return }
      return
    }
    if (key.escape) { onClose(); return }
    if (key.upArrow && tasks.length) { setSelected((value) => (value - 1 + tasks.length) % tasks.length); return }
    if (key.downArrow && tasks.length) { setSelected((value) => (value + 1) % tasks.length); return }
    if (key.pageUp && tasks.length) { setSelected((value) => (value - visibleCount + tasks.length) % tasks.length); return }
    if (key.pageDown && tasks.length) { setSelected((value) => (value + visibleCount) % tasks.length); return }
    if (key.home && tasks.length) { setSelected(0); return }
    if (key.end && tasks.length) { setSelected(tasks.length - 1); return }
    if (key.return && tasks[selected]) openDetails(tasks[selected])
  })

  if (detailId && selectedTask) {
    const active = activeStatuses.has(selectedTask.status)
    const placeholder = active ? '等待命令输出…' : '该任务没有输出。'
    const outputLines = (output?.content || placeholder).replace(/\r$/gmu, '').split('\n')
    const outputRows = Math.max(3, rows - 16)
    const end = Math.max(0, outputLines.length - outputScroll)
    const shownOutput = outputLines.slice(Math.max(0, end - outputRows), end)
    return <Box flexDirection="column" borderStyle="round" borderColor={theme.accent} paddingX={1} marginTop={1}>
      <Text bold {...inkColor(theme.accentStrong)}>后台任务详情</Text>
      <Text>
        <Text bold {...inkColor(statusColor(selectedTask.status, theme))}>{active ? '◐ ' : ''}{displayStatus(selectedTask)}</Text>
        <Text dimColor> · {taskKind(selectedTask)} · {selectedTask.effect === 'read_only' ? '只读命令' : '修改工作区'}{selectedTask.pid !== null ? ` · PID ${selectedTask.pid}` : ''}{deliveryStatus(selectedTask) ? ` · ${deliveryStatus(selectedTask)}` : ''}</Text>
      </Text>
      <Text bold>命令</Text>
      <Text wrap="truncate-end">! {selectedTask.command}</Text>
      <Text dimColor wrap="truncate-end">工作目录 · {selectedTask.cwd}</Text>
      <Text dimColor>运行时长 · {duration(selectedTask)} · 退出状态 · {exitStatus(selectedTask)}</Text>
      <Text bold>输出 {active && <Text {...inkColor(theme.accent)}>· 实时更新</Text>}</Text>
      <Box flexDirection="column" borderStyle="single" borderColor={theme.secondary} paddingX={1} height={outputRows + 2} overflow="hidden">
        {shownOutput.map((line, index) => <Text key={`${index}-${line}`} wrap="truncate-end">{line || ' '}</Text>)}
      </Box>
      {selectedTask.error && <Text {...inkColor(theme.danger)}>! {selectedTask.error}</Text>}
      {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
      {confirmingStop
        ? <Text {...inkColor(theme.danger)}>停止会终止命令及其子进程，已有输出会保留 · Enter 确认 · Esc 取消</Text>
        : <Text dimColor>↑↓/PgUp/PgDn 滚动输出 · {output?.has_more_before ? 'L 加载更早 · ' : ''}{stoppableStatuses.has(selectedTask.status) ? 'S 停止 · ' : ''}Esc 返回 · Ctrl+B 关闭</Text>}
      {stopping && <Text {...inkColor(theme.warning)}>◐ 正在停止…</Text>}
    </Box>
  }

  const start = Math.max(0, Math.min(selected - Math.floor(visibleCount / 2), tasks.length - visibleCount))
  const railHeight = Math.min(visibleCount, tasks.length) * 4
  const thumbHeight = tasks.length ? Math.max(1, Math.round(railHeight * Math.min(visibleCount, tasks.length) / tasks.length)) : 0
  const maxStart = Math.max(0, tasks.length - visibleCount)
  const thumbTop = maxStart ? Math.round(start / maxStart * (railHeight - thumbHeight)) : 0
  return <Box flexDirection="column" borderStyle="round" borderColor={theme.accent} paddingX={1} marginTop={1}>
    <Box justifyContent="space-between">
      <Text><Text bold {...inkColor(theme.accentStrong)}>后台任务</Text><Text dimColor> · 仅显示当前会话</Text></Text>
      <Text dimColor>{loading ? '读取中' : tasks.length ? `${selected + 1}/${tasks.length}` : '0 个'}</Text>
    </Box>
    <Box flexDirection="column" position="relative" paddingRight={tasks.length > visibleCount ? 1 : 0}>
      {tasks.slice(start, start + visibleCount).map((task, offset) => {
        const active = start + offset === selected
        const delivery = deliveryStatus(task)
        return <Box key={task.id} flexDirection="column" borderStyle="round"
          borderColor={active ? theme.accentStrong : theme.secondary} paddingX={1}>
          <Text><Text bold={active} {...inkColor(active ? theme.accentStrong : undefined)}>{active ? '❯ ' : '  '}{taskKind(task)}</Text><Text {...inkColor(statusColor(task.status, theme))}> · {displayStatus(task)}</Text><Text dimColor> · {duration(task)}{task.exit_code !== null ? ` · 退出码 ${task.exit_code}` : ''}{delivery ? ` · ${delivery}` : ''}</Text></Text>
          <Text wrap="truncate-end" dimColor>{task.command}</Text>
        </Box>
      })}
      {tasks.length > visibleCount && <Box position="absolute" top={0} right={0} flexDirection="column">
        {Array.from({length: railHeight}, (_, row) => {
          const thumb = row >= thumbTop && row < thumbTop + thumbHeight
          return <Text key={row} {...inkColor(thumb ? theme.accentStrong : theme.secondary)}>{thumb ? '┃' : '│'}</Text>
        })}
      </Box>}
    </Box>
    {!tasks.length && !loading && !error && <Text dimColor>当前会话没有后台任务。</Text>}
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
    <Text dimColor>↑↓ 循环 · PgUp/PgDn 翻页 · Home/End 首尾 · Enter 查看详情 · Esc/Ctrl+B 关闭</Text>
  </Box>
}
