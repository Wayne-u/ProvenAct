import { ChevronDown, FileDiff, RotateCcw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import type { ConversationRun, RunEvent, WorkspaceChanges } from '../../shared/types'

export function CodeChangesCard({ run, events, disabled, onRevert }: {
  run: ConversationRun
  events: RunEvent[]
  disabled: boolean
  onRevert?: () => void
}) {
  const [changes, setChanges] = useState<WorkspaceChanges | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [visibleCount, setVisibleCount] = useState(50)
  const [error, setError] = useState('')
  const workspaceRevision = events.reduce((latest, event) => (
    event.event_type === 'tool_finished'
      && event.status === 'succeeded'
      && event.tool?.tool_name === 'edit_file'
      ? Math.max(latest, event.id)
      : latest
  ), 0)

  useEffect(() => {
    if (!run.workspace_change_count) return
    let current = true
    api<WorkspaceChanges>(`/runs/${run.id}/workspace-changes`)
      .then((result) => { if (current) { setChanges(result); setError('') } })
      .catch((reason) => { if (current) setError((reason as Error).message) })
    return () => { current = false }
  }, [run.id, run.workspace_change_count, workspaceRevision])

  if (!run.workspace_change_count) return null
  const files = changes?.changes.filter((item) => item.content_kind === 'text') ?? []
  const visibleChanges = files.slice(0, visibleCount)
  const title = changes
    ? changes.source_change_count
      ? `已编辑 ${changes.source_change_count} 个文件${changes.metadata_change_count ? ` · 产物 ${changes.metadata_change_count}` : ''}`
      : `生成 ${changes.metadata_change_count} 个非源码文件`
    : `检测到 ${run.workspace_change_count} 项工作区变化`
  const lineChanges = changes && (changes.added_lines > 0 || changes.deleted_lines > 0)
    ? { added: changes.added_lines, deleted: changes.deleted_lines }
    : null
  const lineChangeLabel = lineChanges
    ? [lineChanges.added > 0 ? `新增 ${lineChanges.added} 行` : '', lineChanges.deleted > 0 ? `删除 ${lineChanges.deleted} 行` : ''].filter(Boolean).join('，')
    : ''
  return <section className="code-changes-card">
    <header>
      <FileDiff size={15} />
      <button type="button" className="code-changes-toggle" onClick={() => setExpanded((value) => !value)} disabled={!changes}>
        <div className="code-changes-title">
          <strong>{title}</strong>
          {lineChanges && <span className="code-line-delta" aria-label={lineChangeLabel}>
            {lineChanges.added > 0 && <b className="added">+{lineChanges.added}</b>}
            {lineChanges.deleted > 0 && <b className="deleted">-{lineChanges.deleted}</b>}
          </span>}
        </div>
        <span className="code-change-paths">{files.slice(0, 3).map((item) => item.path).join(' · ') || (error ? `读取失败：${error}` : '正在读取变更')}</span>
        <ChevronDown className={expanded ? 'open' : ''} size={13} />
      </button>
      {run.can_revert && onRevert && <button type="button" className="code-revert" onClick={onRevert} disabled={disabled} title="撤销本次代码修改"><RotateCcw size={14} /> 撤销</button>}
    </header>
    {expanded && changes && <div className="code-change-list">
      {visibleChanges.map((item) => <div key={item.id}><code>{item.path}</code><span>{item.change_type === 'created' ? '新增' : item.change_type === 'deleted' ? '删除' : '修改'}{item.content_kind === 'metadata' ? ' · 仅元数据' : ''}</span></div>)}
      {visibleCount < files.length && <button type="button" onClick={() => setVisibleCount((count) => count + 50)}>再显示 {Math.min(50, files.length - visibleCount)} 个</button>}
    </div>}
  </section>
}
