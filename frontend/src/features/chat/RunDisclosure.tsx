import { ChevronRight, CircleAlert, LoaderCircle } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, ResearchStep, RunEvent } from '../../shared/types'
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
  if (run.mode === 'chat') {
    if (!terminal.has(run.status)) return `${run.current_activity || '正在回答'} · 工具 ${run.tool_calls_used}/${run.max_tool_calls}`
    if (run.status === 'failed') return `回答失败 · ${run.error || '运行异常'}`
    if (run.status === 'canceled') return '回答已取消'
    return `调用 ${run.tool_calls_used} 个工具 · ${Math.max(citationCount, evidenceCount(events))} 条证据${elapsed(run) ? ` · ${elapsed(run)}` : ''}`
  }
  if (!terminal.has(run.status)) {
    return `深度研究 · 并行 ${run.active_agent_count}/${run.max_parallel_agents} · 工具 ${run.tool_calls_used}/${run.max_tool_calls} · ${run.current_activity || '准备中'}`
  }
  if (run.status === 'failed') return `深度研究失败 · ${run.error || '运行异常'}`
  if (run.status === 'canceled') return '深度研究已取消'
  return `研究完成 · ${run.steps.length} 个步骤 · ${run.tool_calls_used} 次工具调用${run.has_evidence_gaps ? ' · 存在证据缺口' : ''}`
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

function StepDisclosure({ step, events, dependencies }: { step: ResearchStep; events: RunEvent[]; dependencies: number[] }) {
  const [open, setOpen] = useState(['running', 'reviewing_active'].includes(step.status))
  const timelineEvents = visibleEvents(events).filter((event) => Boolean(event.tool) || event.event_type === 'assistant_note')
  return (
    <details className={`research-step ${step.status}`} open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        <ChevronRight size={14} />
        <span><strong>{step.title}{step.supplemental ? ' · 补证' : ''}</strong><small>{step.current_activity || step.status} · 证据 {step.evidence_count}{dependencies.length > 0 ? ` · 依赖步骤 ${dependencies.join('、')}` : ''}</small></span>
      </summary>
      <div className="research-step-body">
        <p><b>验收条件：</b>{step.acceptance_criteria}</p>
        {step.termination_reason && <p><b>检索结束：</b>{step.termination_reason}</p>}
        {step.result_summary && (
          <section className="research-step-result">
            <h5>研究结论</h5>
            <MarkdownContent enabled text={step.result_summary} />
          </section>
        )}
        {step.review_summary && <p><b>评审：</b>{step.review_summary}</p>}
        {step.missing_evidence.length > 0 && <p className="evidence-gap"><b>证据缺口：</b>{step.missing_evidence.join('；')}</p>}
        <Timeline events={timelineEvents} />
      </div>
    </details>
  )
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
  const globalEvents = events.filter((event) => !event.step_id)
  const displayedGlobalEvents = run.mode === 'chat'
    ? visibleEvents(globalEvents).filter((event) => Boolean(event.tool) || event.event_type === 'assistant_note')
    : visibleEvents(globalEvents).filter((event) => !event.title.startsWith('并行执行'))
  const stepNumbers = new Map(run.steps.map((step, index) => [step.key, index + 1]))
  return (
    <details
      className={`run-disclosure ${run.mode} ${run.status}`}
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
        {run.mode === 'deep_research' && run.steps.length > 0
          ? <div className="research-steps">{run.steps.map((step) => (
            <StepDisclosure
              key={step.id}
              step={step}
              events={events.filter((event) => event.step_id === step.id)}
              dependencies={step.depends_on.flatMap((key) => stepNumbers.has(key) ? [stepNumbers.get(key)!] : [])}
            />
          ))}</div>
          : null}
        <Timeline events={displayedGlobalEvents} />
        {run.workspace_change_count > 0 && (
          <p className="run-change-note">
            本次记录 {run.workspace_change_count} 个工作区文件变化；构建目录和二进制不参与回退。
            {run.reverted_at ? ' 源码改动已回退。' : ''}
          </p>
        )}
        <div className="run-actions">
          {active && <button type="button" disabled={actionBusy || run.status === 'canceling'} onClick={onCancel}>取消{run.mode === 'deep_research' ? '研究' : '回答'}</button>}
          {run.can_revert && <button type="button" disabled={actionBusy} onClick={onRevert}>回退本次源码改动</button>}
          {!active && <button type="button" disabled={actionBusy} onClick={onRestart}>重新{run.mode === 'deep_research' ? '研究' : '回答'}</button>}
        </div>
      </div>
    </details>
  )
}
