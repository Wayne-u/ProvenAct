import { CornerDownRight, GitFork, RotateCcw, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, Message, MessageReference, RunEvent } from '../../shared/types'
import { RunDisclosure } from './RunDisclosure'
import { CodeChangesCard } from './CodeChangesCard'
import { citationHref, citationKey, citationLabel } from './citations'
import { MessageAttachments } from './MessageAttachments'
import { projectAssistantStream } from './assistantStream'

function messageText(message: Message, run?: ConversationRun) {
  if (message.content) return message.content
  if (message.status === 'failed' || run?.status === 'failed') return `生成失败：${message.error || run?.error || '未知错误'}`
  if (message.status === 'canceled' || run?.status === 'canceled') return '任务已取消，未生成正式答案。'
  return ''
}

function tokenLabel(value: number) {
  return value < 1000 ? `${value}` : `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)}K`
}

function referenceLabel(reference: MessageReference) {
  if (reference.kind === 'workspace_path') return `@项目/${reference.path.replace(/\\/g, '/')}`
  const source = `@知识库/${reference.knowledge_base_name}`
  if (reference.kind === 'knowledge_base') {
    return `${source}${reference.source_deleted ? '（来源已删除）' : ''}`
  }
  const deleted = reference.source_deleted
    ? '（来源已删除）'
    : reference.folder_deleted ? '（文件夹已删除）' : ''
  return `${source}/${reference.folder_path}${deleted}`
}

export function MessageCard({
  message,
  run,
  events,
  onRestart,
  onRevert,
  onLoadEvents,
  onRollback,
  onFork,
  actionBusy = false,
}: {
  message: Message
  run?: ConversationRun
  events: RunEvent[]
  onRestart: () => void
  onRevert?: () => void
  onLoadEvents: () => void
  onRollback?: (mode: 'code' | 'context' | 'both') => void
  onFork?: () => void
  actionBusy?: boolean
}) {
  const [rollbackOpen, setRollbackOpen] = useState(false)
  const stream = message.role === 'assistant' && run
    ? projectAssistantStream(message, run, events)
    : null
  const text = stream
    ? stream.text || (run && ['failed', 'canceled'].includes(run.status) ? messageText(message, run) : '')
    : messageText(message, run)
  const guidance = message.role === 'assistant' && run
    ? [
        ...(message.guidance || []),
        ...events
          .filter((event) => event.event_type === 'guidance_applied')
          .map((event) => ({ id: event.id, content: event.detail, created_at: event.created_at })),
      ].filter((item, index, items) => items.findIndex((entry) => entry.id === item.id) === index)
    : []
  const citations = message.citations.length > 0 && (
    <div className="citation-chips">{message.citations.map((citation) => (
      citationHref(citation)
        ? <a key={citationKey(citation)} href={citationHref(citation)!} target="_blank" rel="noopener noreferrer"><span>{citation.index}</span>{citationLabel(citation)}</a>
        : <span className="citation-code" key={citationKey(citation)}><span>{citation.index}</span>{citationLabel(citation)}</span>
    ))}</div>
  )
  return (
    <article className={`message ${message.role}`}>
      <div className="message-body">
        {guidance.length > 0 && <div className="message-guidance-list" aria-label="已应用用户引导">{guidance.map((item) => (
          <div className="message-guidance" key={item.id}>
            <span><CornerDownRight size={13} />引导</span>
            <MarkdownContent enabled={false} text={item.content} />
          </div>
        ))}</div>}
        {message.role === 'assistant' && run && (
          <RunDisclosure
            run={run}
            events={events}
            progressStreaming={stream?.progressStreaming || false}
            citationCount={message.citations.length}
            onRestart={onRestart}
            onLoadEvents={onLoadEvents}
            actionBusy={actionBusy}
          />
        )}
        {message.role === 'user' && <MessageAttachments attachments={message.attachments || []} />}
        {message.role === 'user' && run?.active_skill?.invocation === 'manual' ? (
          <div className="message-user-prompt"><span className="message-user-skill"><Sparkles size={14} /><strong>{run.active_skill.name}</strong></span>{text && <MarkdownContent enabled={false} text={text} />}</div>
        ) : text && <div><MarkdownContent enabled={message.role === 'assistant'} text={text} /></div>}
        {message.role === 'user' && message.references.length ? (
          <small className="message-scope">
            {message.references.map(referenceLabel).join('、')}
          </small>
        ) : null}
        {citations}
        {message.role === 'assistant' && run && <CodeChangesCard run={run} events={events} disabled={actionBusy} onRevert={onRevert} />}
        {message.role === 'assistant' && (run || message.model_label) && (
          <div className="message-meta">
            {run && ['succeeded', 'failed', 'canceled'].includes(run.status) && <div className="message-actions">
              <button type="button" title="回滚" aria-label="回滚" disabled={actionBusy} onClick={() => setRollbackOpen((value) => !value)}><RotateCcw size={13} /></button>
              {rollbackOpen && <div className="rollback-menu">{(['code', 'context', 'both'] as const).map((mode) => <button type="button" key={mode} onClick={() => { setRollbackOpen(false); onRollback?.(mode) }}>{mode === 'code' ? '仅代码' : mode === 'context' ? '仅会话' : '代码与会话'}</button>)}</div>}
              <button type="button" title="从此处 Fork" aria-label="从此处 Fork" disabled={actionBusy} onClick={onFork}><GitFork size={13} /></button>
            </div>}
            <small className="message-model">{run ? `累计输入 ${tokenLabel(run.input_tokens)} · 累计输出 ${tokenLabel(run.output_tokens)}` : ''}{run && message.model_label ? ' · ' : ''}{message.model_label || ''}</small>
          </div>
        )}
      </div>
    </article>
  )
}
