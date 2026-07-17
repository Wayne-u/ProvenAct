import { CheckCircle2, CircleAlert, LoaderCircle } from 'lucide-react'
import type { DisplayField, ToolExecution } from '../../shared/types'
import { citationGroupKey, citationHref, citationKey, citationLabel } from './citations'

function groupedCitations(citations: ToolExecution['citations']) {
  const groups = new Map<string, { citation: ToolExecution['citations'][number]; count: number }>()
  for (const citation of citations) {
    const key = citationGroupKey(citation)
    const group = groups.get(key)
    if (group) group.count += 1
    else groups.set(key, { citation, count: 1 })
  }
  return [...groups.values()]
}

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

export function ToolExecutionDetails({ tool, progress = '' }: { tool: ToolExecution; progress?: string }) {
  const running = tool.status === 'running'
  const planned = tool.status === 'planned'
  const failed = tool.status === 'error' || tool.status === 'canceled'
  const stateLabel = failed ? (tool.status === 'canceled' ? '已取消' : '失败') : running ? '执行中' : planned ? '等待执行' : '完成'
  return (
    <details className={`tool-execution ${failed ? 'failed' : tool.status}`}>
      <summary>
        {running || planned ? <LoaderCircle className={running ? 'spin' : ''} size={14} /> : failed ? <CircleAlert size={14} /> : <CheckCircle2 size={14} />}
        <div className="tool-execution-title"><strong>{tool.display_name}</strong>{tool.summary && <small>{tool.summary}</small>}</div>
        <span>{stateLabel}{tool.elapsed_ms ? ` · ${(tool.elapsed_ms / 1000).toFixed(1)} 秒` : ''}</span>
      </summary>
      <div className="tool-execution-body">
        <FieldList title="调用参数" fields={tool.parameters} />
        <FieldList title="执行结果" fields={tool.results} />
        {running && progress && <pre className="tool-live-output">{progress}</pre>}
        {tool.error && <p className="tool-error">{tool.error}</p>}
        {tool.citations.length > 0 && (
          <section className="tool-field-section">
            <h5>引用证据</h5>
            <div className="tool-citations">{groupedCitations(tool.citations).map(({ citation, count }) => {
              const label = `${citationLabel(citation)}${count > 1 ? ` · ${count} 个片段` : ''}`
              const href = citationHref(citation)
              return href
                ? <a key={citationKey(citation)} href={href} target="_blank" rel="noreferrer">{label}</a>
                : <span key={citationKey(citation)}>{label}</span>
            })}</div>
          </section>
        )}
      </div>
    </details>
  )
}
