import { ChevronRight, CircleAlert, LoaderCircle } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, RunEvent } from '../../shared/types'
import { ToolExecutionDetails } from './ToolExecutionDetails'
import { citationKey } from './citations'

const terminal = new Set(['canceled', 'succeeded', 'failed'])
const syntheticEmptyNotePrefix = '模型本轮未返回可见说明；'

function elapsed(run: ConversationRun) {
  if (!run.started_at) return ''
  const end = run.finished_at ? Date.parse(run.finished_at) : Date.now()
  return `${Math.max(0, (end - Date.parse(run.started_at)) / 1000).toFixed(1)} 秒`
}

function evidenceCount(events: RunEvent[]) {
  return new Set(events.flatMap((event) => event.citations.map((citation) => citation.evidence_id || citationKey(citation)))).size
}

function compactStatus(run: ConversationRun, events: RunEvent[], citationCount: number) {
  if (run.status === 'awaiting_approval') return `等待批准 · ${run.pending_approvals.length} 个调用`
  if (!terminal.has(run.status)) return `${run.current_activity || '正在回答'} · 工具 ${run.tool_calls_used}/${run.max_tool_calls}`
  if (run.status === 'failed') return `回答失败 · ${run.error || '运行异常'}`
  if (run.status === 'canceled') return '回答已取消'
  return `调用 ${run.tool_calls_used} 个工具 · ${Math.max(citationCount, evidenceCount(events))} 条证据${elapsed(run) ? ` · ${elapsed(run)}` : ''}`
}

function visibleEvents(events: RunEvent[]) {
  const lastToolEvent = new Map<string, number>()
  events.forEach((event) => { if (event.tool) lastToolEvent.set(event.tool.id, event.id) })
  return events.filter((event) => {
    if (event.event_type === 'assistant_note' && event.detail.startsWith(syntheticEmptyNotePrefix)) return false
    return !event.tool || lastToolEvent.get(event.tool.id) === event.id
  })
}

function EventRow({ event }: { event: RunEvent }) {
  if (event.tool) return <ToolExecutionDetails tool={event.tool} progress={event.event_type === 'tool_progress' ? event.detail : ''} />
  if (event.event_type === 'assistant_note') {
    return <div className="run-note"><MarkdownContent enabled text={event.detail} /></div>
  }
  return (
    <div className={`run-event ${event.status}`}>
      <span className="run-event-marker">{event.status === 'running' ? <LoaderCircle className="spin" size={13} /> : event.status === 'failed' ? <CircleAlert size={13} /> : <i />}</span>
      <div><strong>{event.title}</strong>{event.detail && <small>{event.detail}</small>}</div>
      <time>{new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
    </div>
  )
}

function Timeline({ events }: { events: RunEvent[] }) {
  return <>{events.map((event) => <EventRow key={event.tool?.id ?? event.id} event={event} />)}</>
}

export function RunDisclosure({
  run,
  events,
  onCancel,
  onRestart,
  onRevert,
  onLoadEvents,
  citationCount,
  actionBusy = false,
}: {
  run: ConversationRun
  events: RunEvent[]
  onCancel: () => void
  onRestart: () => void
  onRevert?: () => void
  onLoadEvents: () => void
  citationCount: number
  actionBusy?: boolean
}) {
  const active = !terminal.has(run.status)
  const [open, setOpen] = useState(active)
  const displayedEvents = visibleEvents(events).filter((event) => Boolean(event.tool) || event.event_type === 'assistant_note')
  return (
    <details
      className={`run-disclosure ${run.status}`}
      open={open}
      onToggle={(event) => {
        const next = event.currentTarget.open
        setOpen(next)
        if (next) onLoadEvents()
      }}
    >
      <summary><ChevronRight size={14} /><span>{compactStatus(run, events, citationCount)}{run.scope.warnings.length ? ` · 范围警告 ${run.scope.warnings.length}` : ''}</span></summary>
      <div className="run-disclosure-body">
        {run.scope.warnings.length > 0 && <div className="scope-warning" role="alert">{run.scope.warnings.map((warning) => <p key={warning}>{warning}</p>)}</div>}
        <Timeline events={displayedEvents} />
        {run.workspace_change_count > 0 && (
          <p className="run-change-note">
            本次记录 {run.workspace_change_count} 个工作区文件变化；构建目录和二进制不参与回退。
            {run.reverted_at ? ' 源码改动已回退。' : ''}
          </p>
        )}
        <div className="run-actions">
          {active && <button type="button" disabled={actionBusy || run.status === 'canceling'} onClick={onCancel}>取消回答</button>}
          {run.can_revert && <button type="button" disabled={actionBusy} onClick={onRevert}>回退本次源码改动</button>}
          {!active && <button type="button" disabled={actionBusy} onClick={onRestart}>重新回答</button>}
        </div>
      </div>
    </details>
  )
}
