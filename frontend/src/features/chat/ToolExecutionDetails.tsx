import { CircleAlert, Download, FilePenLine, FileSearch, Globe2, LoaderCircle, Search, SquareTerminal, Wrench } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiError, getToolOutput } from '../../shared/api'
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

function toolPresentation(toolName: string) {
  if (toolName === 'read_file') return { kind: 'read', Icon: FileSearch }
  if (toolName === 'edit_file') return { kind: 'edit', Icon: FilePenLine }
  if (toolName === 'shell') return { kind: 'shell', Icon: SquareTerminal }
  if (toolName === 'web_search') return { kind: 'web-search', Icon: Search }
  if (toolName === 'web_fetch') return { kind: 'web-fetch', Icon: Globe2 }
  return { kind: 'other', Icon: Wrench }
}

function elapsedLabel(tool: ToolExecution, startedAt: string, now: number) {
  if (tool.status === 'running' && startedAt) {
    const timestamp = /(?:Z|[+-]\d{2}:\d{2})$/i.test(startedAt) ? startedAt : `${startedAt}Z`
    return `已运行 ${Math.max(0, Math.floor((now - Date.parse(timestamp)) / 1000))} 秒`
  }
  if (!tool.elapsed_ms) return ''
  return tool.elapsed_ms < 1000 ? '<1 秒' : `${Math.round(tool.elapsed_ms / 1000)} 秒`
}

function terminalText(value: string) {
  let output = ''
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index)
    if (code === 27) {
      const marker = value[index + 1]
      if (marker === '[') {
        index += 2
        while (index < value.length && !(value.charCodeAt(index) >= 64 && value.charCodeAt(index) <= 126)) index += 1
      } else if (marker === ']') {
        index += 2
        while (index < value.length && value.charCodeAt(index) !== 7 && !(value.charCodeAt(index) === 27 && value[index + 1] === '\\')) index += 1
        if (value.charCodeAt(index) === 27) index += 1
      }
      continue
    }
    if ((code < 32 && code !== 9 && code !== 10 && code !== 13) || code === 127) continue
    output += value[index]
  }
  return output.replace(/\r\n/g, '\n')
}

export function ToolExecutionDetails({ tool, progress = '', startedAt = '' }: { tool: ToolExecution; progress?: string; startedAt?: string }) {
  const running = tool.status === 'running'
  const planned = tool.status === 'planned'
  const deferred = tool.status === 'deferred'
  const failed = tool.status === 'error' || tool.status === 'canceled'
  const stateLabel = failed ? (tool.status === 'canceled' ? '已取消' : '失败') : running ? '执行中' : planned ? '等待执行' : deferred ? '已延后' : '完成'
  const shell = tool.tool_name === 'shell'
  const presentation = toolPresentation(tool.tool_name)
  const ToolIcon = presentation.Icon
  const command = shell ? String(tool.parameters.find((field) => field.label === '命令')?.value || '') : ''
  const [open, setOpen] = useState(false)
  const [output, setOutput] = useState('')
  const [outputLoading, setOutputLoading] = useState(false)
  const [outputError, setOutputError] = useState('')
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!running || !startedAt) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [running, startedAt])
  const elapsed = elapsedLabel(tool, startedAt, now)

  useEffect(() => {
    if (!shell || !open || planned || deferred) return
    let disposed = false
    let refreshing = false
    const refresh = async () => {
      if (refreshing) return
      refreshing = true
      if (!running) setOutputLoading(true)
      try {
        const value = await getToolOutput(tool.id)
        if (!disposed) {
          setOutput(value)
          setOutputError('')
        }
      } catch (error) {
        if (!disposed && !(running && error instanceof ApiError && error.status === 404)) {
          setOutputError((error as Error).message)
        }
      } finally {
        refreshing = false
        if (!disposed) setOutputLoading(false)
      }
    }
    void refresh()
    if (!running) return () => { disposed = true }
    const timer = window.setInterval(() => { void refresh() }, 1000)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [deferred, open, planned, running, shell, tool.id])

  const visibleOutput = output
    || progress
    || outputError
    || (running ? '等待命令输出…' : outputLoading ? '正在读取完整输出…' : '')

  return (
    <details className={`tool-execution tool-kind-${presentation.kind} ${failed ? 'failed' : tool.status}`} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        <ToolIcon size={14} />
        <div className="tool-execution-title"><strong>{tool.display_name}</strong>{tool.summary && <small>{tool.summary}</small>}</div>
        <span className="tool-execution-state">{failed ? <CircleAlert size={12} /> : (running || planned) ? <LoaderCircle className={running ? 'spin' : ''} size={12} /> : null}{running && elapsed ? elapsed : `${stateLabel}${elapsed ? ` · ${elapsed}` : ''}`}</span>
      </summary>
      <div className="tool-execution-body">
        {shell ? <section className="shell-output">
          <h5>Shell</h5>
          <pre>{command && <><span className="shell-command">$ {command}</span>{'\n'}</>}{terminalText(visibleOutput)}</pre>
        </section> : <>
          <FieldList title="调用参数" fields={tool.parameters} />
          <FieldList title="执行结果" fields={tool.results} />
          {running && progress && <pre className="tool-live-output">{progress}</pre>}
        </>}
        {tool.error && <p className="tool-error">{tool.error}</p>}
        {tool.error_code && <code className="tool-error-code">{tool.error_code}</code>}
        {!shell && tool.artifact_available && <a className="tool-artifact-link" href={`/api/tool-executions/${tool.id}/output`} target="_blank" rel="noopener noreferrer" download={tool.artifact_media_type === 'application/pdf' ? true : undefined}><Download size={13} />{tool.artifact_media_type === 'application/pdf' ? '下载 PDF' : '打开完整输出'}{tool.artifact_byte_count ? ` · ${(tool.artifact_byte_count / 1024).toFixed(1)} KB` : ''}</a>}
        {tool.citations.length > 0 && (
          <section className="tool-field-section">
            <h5>引用证据</h5>
            <div className="tool-citations">{groupedCitations(tool.citations).map(({ citation, count }) => {
              const label = `${citationLabel(citation)}${count > 1 ? ` · ${count} 个片段` : ''}`
              const href = citationHref(citation)
              return href
                ? <a key={citationKey(citation)} href={href} target="_blank" rel="noopener noreferrer">{label}</a>
                : <span key={citationKey(citation)}>{label}</span>
            })}</div>
          </section>
        )}
      </div>
    </details>
  )
}
