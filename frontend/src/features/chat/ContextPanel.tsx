import { RefreshCw } from 'lucide-react'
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

  const used = preview?.used_tokens ?? 0
  const usedPercent = preview ? Math.max(0, Math.min(100, Math.round(used / preview.input_limit * 100))) : 0
  const cached = preview?.agent_cached_input_tokens ?? 0
  const total = preview?.agent_input_tokens ?? 0
  return (
    <div className="context-control" ref={root}>
      <button type="button" className="context-trigger" aria-label="查看上下文" title={profileId ? `上下文已使用 ${usedPercent}%` : '请先选择模型'} onClick={() => onOpen(!open)} disabled={!profileId}>
        <svg className="context-ring" viewBox="0 0 24 24" aria-hidden="true">
          <circle className="context-ring-track" cx="12" cy="12" r="9" />
          <circle className="context-ring-value" cx="12" cy="12" r="9" pathLength="100" style={{ strokeDashoffset: 100 - usedPercent }} />
        </svg>
      </button>
      {open && <div className="context-popover" role="dialog" aria-label="上下文预算">
        <div className="context-popover-head">
          <div><strong>{preview ? tokenLabel(used) : '—'} 已用</strong><span>{preview ? `${tokenLabel(preview.available_tokens)} 剩余` : '正在读取'}</span></div>
          <button type="button" aria-label="刷新上下文预算" onClick={() => void loadPreview()} disabled={loading}><RefreshCw className={loading ? 'spin' : ''} size={14} /></button>
        </div>
        {error && <p className="context-error">{error}</p>}
        {preview && <div className="context-budget-list">
          <BudgetRow label="固定指令与工具" value={preview.system_tokens + preview.tool_schema_tokens} />
          <BudgetRow label="运行记忆" value={preview.session_memory_tokens} />
          <BudgetRow label="跨轮压缩状态" value={preview.semantic_tokens} />
          <BudgetRow label="最近工具记录" value={preview.historical_tool_context_tokens} />
          <BudgetRow label="用户与回答" value={preview.dialogue_tokens} />
          <BudgetRow label="当前工具过程" value={preview.active_tool_context_tokens} />
          <BudgetRow label="输出与安全预留" value={preview.output_tokens + preview.safety_tokens} />
          <BudgetRow label="主 Agent 缓存命中率" value={total ? Math.round(cached / total * 100) : 0} percent />
        </div>}
        {active && <small className="context-note">工具运行结束后刷新实际数据。</small>}
      </div>}
    </div>
  )
}
