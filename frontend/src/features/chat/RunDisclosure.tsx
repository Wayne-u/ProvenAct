import { Archive, ChevronRight, CircleAlert, CornerDownRight, LoaderCircle, Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { apiTimestamp } from '../../shared/time'
import type { ConversationRun, Message, RunEvent } from '../../shared/types'
import { ToolExecutionDetails } from './ToolExecutionDetails'
import { citationKey } from './citations'

const terminal = new Set(['canceled', 'succeeded', 'failed'])
const syntheticEmptyNotePrefix = '模型本轮未返回可见说明；'

function elapsed(run: ConversationRun) {
  if (!run.started_at) return ''
  const end = run.finished_at ? apiTimestamp(run.finished_at) : Date.now()
  return `${Math.max(0, (end - apiTimestamp(run.started_at)) / 1000).toFixed(1)} 秒`
}

function evidenceCount(events: RunEvent[]) {
  return new Set(events.flatMap((event) => event.citations.map((citation) => citation.evidence_id || citationKey(citation)))).size
}

function compactStatus(run: ConversationRun, events: RunEvent[], citationCount: number) {
  if (run.status === 'awaiting_approval') return `等待批准 · ${run.pending_approvals.length} 个调用`
  if (run.status === 'waiting_task') return run.current_activity || '等待 Shell 任务完成'
  if (!terminal.has(run.status)) return `${run.current_activity || '正在回答'} · 工具 ${run.tool_execution_count}`
  if (run.status === 'failed') return `回答失败 · ${run.error || '运行异常'}`
  if (run.status === 'canceled') return '回答已取消'
  return `调用 ${run.tool_execution_count} 个工具 · ${Math.max(citationCount, evidenceCount(events))} 条证据${elapsed(run) ? ` · ${elapsed(run)}` : ''}`
}

function visibleEvents(events: RunEvent[]) {
  const toolEvents = new Map<string, { anchor: RunEvent; latest: RunEvent }>()
  events.forEach((event) => {
    if (!event.tool) return
    const current = toolEvents.get(event.tool.id)
    toolEvents.set(event.tool.id, { anchor: current?.anchor || event, latest: event })
  })
  let latestCompactionStart = 0
  let latestCompactionEnd = 0
  events.forEach((event) => {
    if (event.event_type === 'context_compaction_started') latestCompactionStart = event.id
    if (event.event_type === 'context_compaction' || event.event_type === 'context_compaction_finished') latestCompactionEnd = event.id
  })
  return events.flatMap((event) => {
    if (event.event_type === 'assistant_note' && event.detail.startsWith(syntheticEmptyNotePrefix)) return []
    if (event.event_type === 'context_compaction_started') {
      return event.id === latestCompactionStart && event.id > latestCompactionEnd ? [event] : []
    }
    if (!event.tool) return [event]
    const current = toolEvents.get(event.tool.id)!
    if (current.anchor.id !== event.id) return []
    return [{
      ...current.anchor,
      event_type: current.latest.event_type,
      status: current.latest.status,
      title: current.latest.title,
      detail: current.latest.detail,
      fields: current.latest.fields,
      citations: current.latest.citations,
      tool: current.latest.tool,
    }]
  })
}

function mergeGuidanceEvents(events: RunEvent[], guidance: NonNullable<Message['guidance']>) {
  const merged = new Map(events.map((event) => [event.id, event]))
  for (const item of guidance) {
    if (!merged.has(item.id)) {
      merged.set(item.id, {
        id: item.id,
        event_type: 'guidance_applied',
        status: 'succeeded',
        title: '',
        detail: item.content,
        fields: [],
        citations: [],
        tool: null,
        created_at: item.created_at,
      })
    }
  }
  return [...merged.values()].sort((left, right) => left.id - right.id)
}

function EventRow({ event, startedAt = '' }: { event: RunEvent; startedAt?: string }) {
  if (event.tool) return <ToolExecutionDetails tool={event.tool} progress={event.event_type === 'tool_progress' ? event.detail : ''} startedAt={startedAt} />
  if (event.event_type === 'assistant_note') {
    return <div className="run-note"><MarkdownContent enabled text={event.detail} /></div>
  }
  if (event.event_type === 'skill_activated') {
    const invocation = event.fields.find((field) => field.label === '调用方式')?.value
    return (
      <div className="run-event skill-activation-event">
        <span className="run-event-marker"><Sparkles size={13} /></span>
        <div><strong>Skill · {event.title}</strong><small>{invocation === 'model' ? '自动加载' : '显式加载'}</small></div>
        <time>{new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
      </div>
    )
  }
  const compaction = event.event_type.startsWith('context_compaction')
  return (
    <div className={`run-event ${event.status}${compaction ? ' context-compaction-event' : ''}`}>
      <span className="run-event-marker">{event.status === 'running' ? <LoaderCircle className="spin" size={13} /> : event.status === 'failed' ? <CircleAlert size={13} /> : compaction ? <Archive size={13} /> : <i />}</span>
      <div><strong>{event.title}</strong>{event.detail && <small>{event.detail}</small>}</div>
      <time>{new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
    </div>
  )
}

type TimelineItem =
  | { kind: 'process'; note: RunEvent | null; tools: RunEvent[] }
  | { kind: 'guidance'; event: RunEvent }

function timelineItems(events: RunEvent[]): TimelineItem[] {
  const items: TimelineItem[] = []
  let process: { note: RunEvent | null; tools: RunEvent[] } | null = null
  const flush = () => {
    if (process && (process.note || process.tools.length)) items.push({ kind: 'process', ...process })
    process = null
  }
  for (const event of events) {
    if (event.event_type === 'guidance_applied') {
      flush()
      items.push({ kind: 'guidance', event })
    } else if (event.event_type === 'assistant_note') {
      flush()
      process = { note: event, tools: [] }
    } else {
      process ||= { note: null, tools: [] }
      process.tools.push(event)
    }
  }
  flush()
  return items
}

function ProcessGroup({ note, tools, startedAt }: { note: RunEvent | null; tools: RunEvent[]; startedAt: Map<string, string> }) {
  const [open, setOpen] = useState(false)
  const runEvents = tools.filter((event) => !event.tool)
  const toolEvents = tools.filter((event) => event.tool)
  if (!tools.length) return note ? <EventRow event={note} /> : null
  return (
    <section className="run-step">
      {note && <div className="run-step-narrative"><MarkdownContent enabled text={note.detail} /></div>}
      {runEvents.map((event) => <EventRow key={event.id} event={event} />)}
      {toolEvents.length > 0 && <details className="run-step-disclosure" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>
          <ChevronRight size={13} />
          <span>工具详情</span>
          <small>{toolEvents.length} 个工具</small>
        </summary>
        <div className="run-step-tools">{toolEvents.map((event) => <EventRow key={event.tool!.id} event={event} startedAt={startedAt.get(event.tool!.id)} />)}</div>
      </details>}
    </section>
  )
}

function GuidanceTurn({ event }: { event: RunEvent }) {
  return (
    <div className="run-guidance-turn" aria-label="用户引导">
      <div className="message-guidance">
        <span><CornerDownRight size={13} />引导</span>
        <MarkdownContent enabled={false} text={event.detail} />
      </div>
    </div>
  )
}

function Timeline({ events, startedAt }: { events: RunEvent[]; startedAt: Map<string, string> }) {
  return <>{timelineItems(events).map((item) => item.kind === 'guidance'
    ? <GuidanceTurn key={item.event.id} event={item.event} />
    : <ProcessGroup key={item.note?.id ?? item.tools[0].id} note={item.note} tools={item.tools} startedAt={startedAt} />)}</>
}

export function RunDisclosure({
  run,
  events,
  guidance = [],
  progressText = '',
  onRestart,
  onLoadEvents,
  citationCount,
  actionBusy = false,
}: {
  run: ConversationRun
  events: RunEvent[]
  guidance?: Message['guidance']
  progressText?: string
  onRestart: () => void
  onLoadEvents: () => void
  citationCount: number
  actionBusy?: boolean
}) {
  const allEvents = mergeGuidanceEvents(events, guidance)
  const active = !terminal.has(run.status)
  const [open, setOpen] = useState(active)
  useEffect(() => {
    if (!active) setOpen(false)
  }, [active])
  const displayedEvents = visibleEvents(allEvents).filter((event) => (
    Boolean(event.tool)
    || event.event_type === 'assistant_note'
    || event.event_type === 'guidance_applied'
    || event.event_type === 'skill_activated'
    || event.event_type.startsWith('context_compaction')
  ))
  const startedAt = new Map(
    allEvents
      .filter((event) => event.event_type === 'tool_started' && event.tool)
      .map((event) => [event.tool!.id, event.created_at]),
  )
  const explicitStatus = run.status !== 'running' || run.current_activity === '正在压缩上下文'
  const liveLabel = explicitStatus
    ? compactStatus(run, allEvents, citationCount)
    : progressText.trim().replace(/\s+/g, ' ') || compactStatus(run, allEvents, citationCount)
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
      <summary>
        <ChevronRight size={14} />
        <em className={`run-mode-badge ${run.agent_mode}`}>{run.agent_mode === 'plan' ? 'Plan' : 'Default'}</em>
        <span title={active ? liveLabel : undefined}>{active ? liveLabel : compactStatus(run, allEvents, citationCount)}{run.scope.warnings.length ? ` · 范围警告 ${run.scope.warnings.length}` : ''}</span>
      </summary>
      <div className="run-disclosure-body">
        {run.scope.warnings.length > 0 && <div className="scope-warning" role="alert">{run.scope.warnings.map((warning) => <p key={warning}>{warning}</p>)}</div>}
        <Timeline events={displayedEvents} startedAt={startedAt} />
        {!active && <div className="run-actions"><button type="button" disabled={actionBusy} onClick={onRestart}>重新回答</button></div>}
      </div>
    </details>
  )
}
