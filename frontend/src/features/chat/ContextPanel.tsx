import { ChevronDown, Database, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { previewProjectContext } from '../../shared/api'
import type { ContextBudget, RunReference } from '../../shared/types'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'

function tokenLabel(value: number) {
  return value < 1000 ? `${value}` : `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)}K`
}

function BudgetRow({ label, value, percent = false }: { label: string; value: number; percent?: boolean }) {
  return <div className="context-budget-row"><span>{label}</span><strong>{percent ? `${value}%` : tokenLabel(value)}</strong></div>
}

export function ContextPanel({ projectId, conversationId, profileId, thinking, references, open, onOpen, refreshVersion, active }: {
  projectId: string
  conversationId?: string
  profileId: string
  thinking: ThinkingEffort
  references: RunReference[]
  open: boolean
  onOpen: (open: boolean) => void
  refreshVersion: number
  active: boolean
}) {
  const [preview, setPreview] = useState<ContextBudget | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const requestId = useRef(0)
  const lastLoaded = useRef(0)
  const scope = useRef(references)
  const root = useRef<HTMLDivElement>(null)

  const loadPreview = useCallback(async () => {
    const currentRequest = ++requestId.current
    if (!profileId) { setPreview(null); setLoading(false); return }
    lastLoaded.current = Date.now(); setLoading(true); setError('')
    try {
      const result = await previewProjectContext(projectId, {
        profile_id: profileId,
        ...(conversationId ? { conversation_id: conversationId } : {}),
        thinking_effort: thinking,
        references: scope.current,
      })
      if (currentRequest === requestId.current) setPreview(result)
    } catch (loadError) {
      if (currentRequest === requestId.current) setError((loadError as Error).message)
    } finally {
      if (currentRequest === requestId.current) setLoading(false)
    }
  }, [conversationId, profileId, projectId, thinking])

  useEffect(() => { scope.current = references }, [references])
  useEffect(() => { void loadPreview() }, [loadPreview, refreshVersion])
  useEffect(() => { if (open && Date.now() - lastLoaded.current > 10_000) void loadPreview() }, [loadPreview, open])
  useEffect(() => { if (!profileId && open) onOpen(false) }, [onOpen, open, profileId])
  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) onOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [onOpen, open])

  const used = preview ? preview.input_limit - preview.available_tokens - preview.tool_min_tokens : 0
  const cached = preview?.recent_cached_input_tokens ?? 0
  const recent = preview?.recent_input_tokens ?? 0
  return (
    <div className="context-control" ref={root}>
      <button type="button" className="context-trigger" aria-label="查看上下文" title={profileId ? '查看上下文' : '请先选择模型'} onClick={() => onOpen(!open)} disabled={!profileId}><Database size={15} /></button>
      {open && <div className="context-popover" role="dialog" aria-label="上下文预算">
        <div className="context-popover-head">
          <div><strong>{preview ? tokenLabel(used) : '—'} 已用</strong><span>{preview ? `${tokenLabel(preview.available_tokens)} 剩余` : '正在读取'}</span></div>
          <button type="button" aria-label="刷新上下文预算" onClick={() => void loadPreview()} disabled={loading}><RefreshCw className={loading ? 'spin' : ''} size={14} /></button>
        </div>
        {error && <p className="context-error">{error}</p>}
        <button type="button" className="context-expand" aria-expanded={expanded} onClick={() => setExpanded((value) => !value)}>详情 <ChevronDown className={expanded ? 'open' : ''} size={13} /></button>
        {expanded && preview && <div className="context-budget-list">
          <BudgetRow label="固定指令与工具" value={preview.system_tokens + preview.tool_schema_tokens} />
          <BudgetRow label="长期语义状态" value={preview.semantic_tokens} />
          <BudgetRow label="最近对话" value={preview.history_tokens} />
          <BudgetRow label="当前工具过程" value={preview.tool_current_tokens} />
          <BudgetRow label="输出与安全预留" value={preview.output_tokens + preview.safety_tokens} />
          <BudgetRow label="最近缓存命中率" value={recent ? Math.round(cached / recent * 100) : 0} percent />
        </div>}
        {active && <small className="context-note">工具运行结束后刷新实际数据。</small>}
      </div>}
    </div>
  )
}
