import { Bot, ChevronRight, UserRound } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, Message, MessageReference, RunEvent } from '../../shared/types'
import { RunDisclosure } from './RunDisclosure'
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

function reportText(text: string) {
  return text.split(/\n#{1,3}\s*(?:引用清单|参考文献|References)\s*\n/i, 1)[0].trim()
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
  actionBusy = false,
}: {
  message: Message
  run?: ConversationRun
  events: RunEvent[]
  onCancel: () => void
  onRestart: () => void
  onRevert?: () => void
  onLoadEvents: () => void
  actionBusy?: boolean
}) {
  const [fullReport, setFullReport] = useState(false)
  const text = messageText(message, run)
  const report = run?.mode === 'deep_research' && Boolean(message.content)
  const citations = message.citations.length > 0 && (
    <div className="citation-chips">{message.citations.map((citation) => (
      citationHref(citation)
        ? <a key={citationKey(citation)} href={citationHref(citation)!} target="_blank" rel="noreferrer"><span>{citation.index}</span>{citationLabel(citation)}</a>
        : <span className="citation-code" key={citationKey(citation)}><span>{citation.index}</span>{citationLabel(citation)}</span>
    ))}</div>
  )
  return (
    <article className={`message ${message.role} ${run?.mode || ''}`}>
      <span className="message-avatar">{message.role === 'user' ? <UserRound size={16} /> : <Bot size={17} />}</span>
      <div className="message-body">
        <div className="message-label">{message.role === 'user' ? '你' : run?.mode === 'deep_research' ? '深度研究' : '智能助手'}</div>
        {message.role === 'assistant' && run && (
          <RunDisclosure run={run} events={events} citationCount={message.citations.length} onCancel={onCancel} onRestart={onRestart} onRevert={onRevert} onLoadEvents={onLoadEvents} actionBusy={actionBusy} />
        )}
        {report ? (
          <section className={`report-disclosure ${fullReport ? 'open' : ''}`}>
            <button className="report-disclosure-toggle" type="button" aria-expanded={fullReport} onClick={() => setFullReport((value) => !value)}>
              <ChevronRight size={14} />
              <span>{fullReport ? '收起完整报告' : '展开完整报告'}</span>
            </button>
            <div className={`report-content ${fullReport ? '' : 'collapsed'}`}>
              <MarkdownContent enabled text={reportText(message.content)} />
            </div>
            {fullReport && citations}
          </section>
        ) : text && <MarkdownContent enabled={message.role === 'assistant'} text={text} />}
        {message.role === 'user' && message.references.length ? (
          <small className="message-scope">
            {message.references.map(referenceLabel).join('、')}
          </small>
        ) : null}
        {!report && citations}
        {message.role === 'assistant' && (run || message.model_label) && (
          <small className="message-model">
            {run ? `总输入 ${tokenLabel(run.input_tokens)} · 缓存命中 ${tokenLabel(run.cached_input_tokens)}·${run.input_tokens ? Math.round(run.cached_input_tokens / run.input_tokens * 100) : 0}% · 单次输入峰值 ${tokenLabel(run.peak_input_tokens)} · 模型调用 ${run.model_calls}` : ''}{run && message.model_label ? ' · ' : ''}{message.model_label || ''}
          </small>
        )}
      </div>
    </article>
  )
}
