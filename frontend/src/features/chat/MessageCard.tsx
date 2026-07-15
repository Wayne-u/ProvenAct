import { Bot, ChevronRight, FlaskConical, UserRound } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, DocumentFolder, Message, RunEvent } from '../../shared/types'
import { folderPath } from './mentions'
import { RunDisclosure } from './RunDisclosure'
import { citationHref, citationKey, citationLabel } from './citations'

function messageText(message: Message, run?: ConversationRun) {
  if (message.content) return message.content
  if (message.status === 'failed' || run?.status === 'failed') return `生成失败：${message.error || run?.error || '未知错误'}`
  if (message.status === 'canceled' || run?.status === 'canceled') return '任务已取消，未生成正式答案。'
  return ''
}

function reportText(text: string) {
  return text.split(/\n#{1,3}\s*(?:引用清单|参考文献|References)\s*\n/i, 1)[0].trim()
}

export function MessageCard({
  message,
  run,
  events,
  folders,
  canEvaluate,
  onEvaluate,
  onCancel,
  onRestart,
  onLoadEvents,
  onApproval,
}: {
  message: Message
  run?: ConversationRun
  events: RunEvent[]
  folders: DocumentFolder[]
  canEvaluate: boolean
  onEvaluate: () => void
  onCancel: () => void
  onRestart: () => void
  onLoadEvents: () => void
  onApproval: (approvalId: string, decision: 'approve' | 'reject') => Promise<void>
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
        {message.role === 'user' && message.retrieval_folder_ids?.length ? (
          <small className="message-scope">
            {message.retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}
          </small>
        ) : null}
        {message.role === 'user' && message.id && canEvaluate && (
          <button className="message-evaluation" type="button" onClick={onEvaluate}><FlaskConical size={13} />加入评测</button>
        )}
        {!report && citations}
        {message.role === 'assistant' && run && (
          <RunDisclosure run={run} events={events} citationCount={message.citations.length} onCancel={onCancel} onRestart={onRestart} onLoadEvents={onLoadEvents} onApproval={onApproval} />
        )}
        {message.role === 'assistant' && message.model_label && <small className="message-model">{message.model_label}</small>}
      </div>
    </article>
  )
}
