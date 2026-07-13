import { Bot, FlaskConical, UserRound } from 'lucide-react'
import { useState } from 'react'
import { MarkdownContent } from '../../shared/MarkdownContent'
import type { ConversationRun, DocumentFolder, Message, RunEvent } from '../../shared/types'
import { folderPath } from './mentions'
import { RunDisclosure } from './RunDisclosure'

function messageText(message: Message, run?: ConversationRun) {
  if (message.content) return message.content
  if (message.status === 'failed' || run?.status === 'failed') return `生成失败：${message.error || run?.error || '未知错误'}`
  if (message.status === 'canceled' || run?.status === 'canceled') return '任务已取消，未生成正式答案。'
  return ''
}

export function MessageCard({
  message,
  run,
  events,
  folders,
  renderMarkdown,
  canEvaluate,
  onEvaluate,
  onCancel,
  onRestart,
  onLoadEvents,
}: {
  message: Message
  run?: ConversationRun
  events: RunEvent[]
  folders: DocumentFolder[]
  renderMarkdown: boolean
  canEvaluate: boolean
  onEvaluate: () => void
  onCancel: () => void
  onRestart: () => void
  onLoadEvents: () => void
}) {
  const [fullReport, setFullReport] = useState(true)
  const report = run?.mode === 'deep_research' && message.content
  const text = report && !fullReport ? message.report_summary || run?.report_summary || message.content : messageText(message, run)
  return (
    <article className={`message ${message.role} ${run?.mode || ''}`}>
      <span className="message-avatar">{message.role === 'user' ? <UserRound size={16} /> : <Bot size={17} />}</span>
      <div className="message-body">
        <div className="message-label">{message.role === 'user' ? '你' : run?.mode === 'deep_research' ? '深度研究' : '智能助手'}</div>
        {message.role === 'assistant' && run && (
          <RunDisclosure run={run} events={events} citationCount={message.citations.length} onCancel={onCancel} onRestart={onRestart} onLoadEvents={onLoadEvents} />
        )}
        {report && (
          <button className="report-toggle" type="button" onClick={() => setFullReport((value) => !value)}>
            {fullReport ? '收起为执行摘要' : '展开完整报告'}
          </button>
        )}
        {text && <MarkdownContent enabled={message.role === 'assistant' && renderMarkdown} text={text} />}
        {message.role === 'user' && message.retrieval_folder_ids?.length ? (
          <small className="message-scope">
            {message.scope_source === 'inherited' ? '沿用 ' : ''}
            {message.retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}
          </small>
        ) : null}
        {message.role === 'user' && message.id && canEvaluate && (
          <button className="message-evaluation" type="button" onClick={onEvaluate}><FlaskConical size={13} />加入评测</button>
        )}
        {message.citations.length > 0 && (
          <div className="citation-chips">{message.citations.map((citation) => (
            <a key={`${citation.chunk_id}-${citation.index}`} href={`/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`} target="_blank" rel="noreferrer">
              <span>{citation.index}</span>{citation.document_name}{citation.page ? ` · 第 ${citation.page} 页` : ''}
            </a>
          ))}</div>
        )}
        {message.role === 'assistant' && message.model_label && <small className="message-model">{message.model_label}</small>}
      </div>
    </article>
  )
}
