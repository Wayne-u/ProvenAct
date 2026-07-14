import { CheckCircle2, CircleAlert, LoaderCircle } from 'lucide-react'
import type { DisplayField, ToolExecution } from '../../shared/types'

function FieldList({ title, fields }: { title: string; fields: DisplayField[] }) {
  if (!fields.length) return null
  return (
    <section className="tool-field-section">
      <h5>{title}</h5>
      <dl>
        {fields.map((field) => (
          <div key={`${title}-${field.label}`}>
            <dt>{field.label}</dt>
            <dd>{Array.isArray(field.value)
              ? <span className="tool-tags">{field.value.map((value) => <span key={value}>{value}</span>)}</span>
              : field.value}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

export function ToolExecutionDetails({ tool }: { tool: ToolExecution }) {
  const running = tool.status === 'running'
  const failed = tool.status === 'failed'
  return (
    <details className={`tool-execution ${tool.status}`}>
      <summary>
        {running ? <LoaderCircle className="spin" size={14} /> : failed ? <CircleAlert size={14} /> : <CheckCircle2 size={14} />}
        <div className="tool-execution-title"><strong>{tool.display_name}</strong>{tool.summary && <small>{tool.summary}</small>}</div>
        <span>{failed ? '失败' : running ? '执行中' : '完成'}{tool.elapsed_ms ? ` · ${(tool.elapsed_ms / 1000).toFixed(1)} 秒` : ''}</span>
      </summary>
      <div className="tool-execution-body">
        {tool.summary && <p>{tool.summary}</p>}
        <FieldList title="调用参数" fields={tool.parameters} />
        <FieldList title="执行结果" fields={tool.results} />
        {tool.error && <p className="tool-error">{tool.error}</p>}
        {tool.citations.length > 0 && (
          <section className="tool-field-section">
            <h5>引用证据</h5>
            <div className="tool-citations">{tool.citations.map((citation, index) => (
              <a
                key={`${citation.document_id}-${citation.chunk_id || index}`}
                href={`/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`}
                target="_blank"
                rel="noreferrer"
              >
                {citation.document_name}{citation.page ? ` · 第 ${citation.page} 页` : ''}
              </a>
            ))}</div>
          </section>
        )}
      </div>
    </details>
  )
}
