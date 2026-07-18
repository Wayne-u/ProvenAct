import { Bot, GitFork, RotateCcw, UserRound } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, Message, MessageReference, RunEvent } from '../../shared/types'
import { RunDisclosure } from './RunDisclosure'
import { CodeChangesCard } from './CodeChangesCard'
import { citationHref, citationKey, citationLabel } from './citations'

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
  onCancel,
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
  onCancel: () => void
  onRestart: () => void
  onRevert?: () => void
  onLoadEvents: () => void
  onRollback?: (mode: 'code' | 'context' | 'both') => void
  onFork?: () => void
  actionBusy?: boolean
}) {
  const [rollbackOpen, setRollbackOpen] = useState(false)
  const text = messageText(message, run)
  const citations = message.citations.length > 0 && (
    <div className="citation-chips">{message.citations.map((citation) => (
      citationHref(citation)
        ? <a key={citationKey(citation)} href={citationHref(citation)!} target="_blank" rel="noreferrer"><span>{citation.index}</span>{citationLabel(citation)}</a>
        : <span className="citation-code" key={citationKey(citation)}><span>{citation.index}</span>{citationLabel(citation)}</span>
    ))}</div>
  )
  return (
    <article className={`message ${message.role}`}>
      <span className="message-avatar">{message.role === 'user' ? <UserRound size={16} /> : <Bot size={17} />}</span>
      <div className="message-body">
        <div className="message-label">{message.role === 'user' ? '你' : '智能助手'}</div>
        {message.role === 'assistant' && run && (
          <RunDisclosure run={run} events={events} citationCount={message.citations.length} onCancel={onCancel} onRestart={onRestart} onLoadEvents={onLoadEvents} actionBusy={actionBusy} />
        )}
        {text && <MarkdownContent enabled={message.role === 'assistant'} text={text} />}
        {message.role === 'user' && message.references.length ? (
          <small className="message-scope">
            {message.references.map(referenceLabel).join('、')}
          </small>
        ) : null}
        {citations}
        {message.role === 'assistant' && run && <CodeChangesCard run={run} disabled={actionBusy} onRevert={onRevert} />}
        {message.role === 'assistant' && (run || message.model_label) && (
          <div className="message-meta">
            {run && ['succeeded', 'failed', 'canceled'].includes(run.status) && <div className="message-actions">
              <button type="button" title="回滚" aria-label="回滚" disabled={actionBusy} onClick={() => setRollbackOpen((value) => !value)}><RotateCcw size={13} /></button>
              {rollbackOpen && <div className="rollback-menu">{(['code', 'context', 'both'] as const).map((mode) => <button type="button" key={mode} onClick={() => { setRollbackOpen(false); onRollback?.(mode) }}>{mode === 'code' ? '仅代码' : mode === 'context' ? '仅会话' : '代码与会话'}</button>)}</div>}
              <button type="button" title="从此处 Fork" aria-label="从此处 Fork" disabled={actionBusy} onClick={onFork}><GitFork size={13} /></button>
            </div>}
            <small className="message-model">{run ? `总输入 ${tokenLabel(run.input_tokens)} · 缓存命中 ${tokenLabel(run.cached_input_tokens)}·${run.input_tokens ? Math.round(run.cached_input_tokens / run.input_tokens * 100) : 0}% · 单次输入峰值 ${tokenLabel(run.peak_input_tokens)} · 模型调用 ${run.model_calls}` : ''}{run && message.model_label ? ' · ' : ''}{message.model_label || ''}</small>
          </div>
        )}
      </div>
    </article>
  )
}
