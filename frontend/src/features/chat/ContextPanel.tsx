import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { previewProjectContext } from '../../shared/api'
import type { ContextBudget, ConversationRun, RunReference } from '../../shared/types'

function tokenLabel(value: number) {
  return value < 1000 ? `${value}` : `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)}K`
}

function BudgetRow({ label, value, percent = false }: { label: string; value: number; percent?: boolean }) {
  return <div className="context-budget-row"><span>{label}</span><strong>{percent ? `${value}%` : tokenLabel(value)}</strong></div>
}

function liveBudget(preview: ContextBudget | null, run?: ConversationRun): ContextBudget | null {
  if (!preview || !run) return preview
  const categorizedTokens = preview.used_tokens
    - preview.tool_schema_tokens
    - preview.skill_catalog_tokens
    - preview.active_skill_tokens
    - preview.active_tool_context_tokens
    + run.tool_schema_tokens
    + run.skill_catalog_tokens
    + run.active_skill_tokens
    + run.context_tail_tokens
  const modelVisibleTokens = run.context_used_tokens || categorizedTokens
  return {
    ...preview,
    used_tokens: categorizedTokens,
    model_visible_tokens: modelVisibleTokens,
    remaining_tokens: preview.input_limit - modelVisibleTokens,
    active_run_id: run.id,
    generation_id: run.generation_id,
    context_epoch: run.context_epoch,
    tool_schema_tokens: run.tool_schema_tokens,
    skill_catalog_tokens: run.skill_catalog_tokens,
    active_skill_tokens: run.active_skill_tokens,
    active_tool_context_tokens: run.context_tail_tokens,
  }
}

export function ContextPanel({ projectId, conversationId, profileId, references, open, onOpen, refreshVersion, activeRun }: {
  projectId: string
  conversationId?: string
  profileId: string
  references: RunReference[]
  open: boolean
  onOpen: (open: boolean) => void
  refreshVersion: number
  activeRun?: ConversationRun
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
        references: scope.current,
      })
      if (currentRequest === requestId.current) setPreview(result)
    } catch (loadError) {
      if (currentRequest === requestId.current) setError((loadError as Error).message)
    } finally {
      if (currentRequest === requestId.current) setLoading(false)
    }
  }, [conversationId, profileId, projectId])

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

  const budget = useMemo(() => liveBudget(preview, activeRun), [activeRun, preview])
  const used = budget?.model_visible_tokens ?? 0
  const usedPercent = budget ? Math.max(0, Math.min(100, Math.round(used / budget.input_limit * 100))) : 0
  const cached = budget?.agent_cached_input_tokens ?? 0
  const total = budget?.agent_input_tokens ?? 0
  const compacting = activeRun?.current_activity === '正在压缩上下文'
  return (
    <div className="context-control" ref={root}>
      <button type="button" className="context-trigger" aria-label="查看上下文" title={profileId ? `上下文已使用 ${usedPercent}%` : '请先选择模型'} onClick={() => onOpen(!open)} disabled={!profileId}>
        <svg className="context-ring" viewBox="0 0 24 24" aria-hidden="true">
          <circle className="context-ring-track" cx="12" cy="12" r="9" />
          <circle className="context-ring-value" cx="12" cy="12" r="9" pathLength="100" style={{ strokeDashoffset: 100 - usedPercent }} />
        </svg>
      </button>
      {open && <div className="context-popover" role="dialog" aria-label="上下文预算">
        {compacting ? <div className="context-compacting">正在压缩上下文</div> : <>
          <div className="context-popover-head">
            <div><strong>{budget ? tokenLabel(used) : '—'} 已用</strong><span>{budget ? `${tokenLabel(budget.remaining_tokens)} 剩余` : '正在读取'}</span></div>
            <button type="button" aria-label="刷新上下文预算" onClick={() => void loadPreview()} disabled={loading}><RefreshCw className={loading ? 'spin' : ''} size={14} /></button>
          </div>
          {error && <p className="context-error">{error}</p>}
          {budget && <>
            <div className="context-budget-list context-budget-summary">
              <BudgetRow label="固定指令与 Skill" value={budget.system_tokens + budget.tool_schema_tokens + budget.skill_catalog_tokens + budget.active_skill_tokens} />
              <BudgetRow label="会话上下文" value={budget.semantic_tokens + budget.dialogue_tokens} />
              <BudgetRow label="工具上下文" value={budget.historical_tool_context_tokens + budget.active_tool_context_tokens} />
            </div>
            <details className="context-budget-details">
              <summary>详情</summary>
              <div className="context-budget-list">
                <BudgetRow label="系统指令" value={budget.system_tokens} />
                <BudgetRow label="工具 Schema" value={budget.tool_schema_tokens} />
                <BudgetRow label="Skill 目录" value={budget.skill_catalog_tokens} />
                <BudgetRow label="活动 Skill" value={budget.active_skill_tokens} />
                <BudgetRow label="语义状态" value={budget.semantic_tokens} />
                <BudgetRow label="对话" value={budget.dialogue_tokens} />
                <BudgetRow label="历史工具" value={budget.historical_tool_context_tokens} />
                <BudgetRow label="当前工具" value={budget.active_tool_context_tokens} />
                <BudgetRow label="输入上限" value={budget.input_limit} />
                <BudgetRow label="模型输出上限" value={budget.output_tokens} />
                <BudgetRow label="安全预留" value={budget.safety_tokens} />
                <BudgetRow label="工具启动最低余量" value={budget.tool_min_tokens} />
                <BudgetRow label="当前模型输入" value={budget.model_visible_tokens} />
                <BudgetRow label={`L3 触发水位（${budget.compaction_trigger_ratio}%）`} value={budget.compaction_trigger_tokens} />
                <BudgetRow label={`L3 回落目标（${budget.compaction_target_ratio}%）`} value={budget.compaction_target_tokens} />
                <BudgetRow label="Generation" value={budget.generation} />
                <BudgetRow label="Context Epoch" value={budget.context_epoch} />
                <BudgetRow label="主 Agent 缓存命中率" value={total ? Math.round(cached / total * 100) : 0} percent />
              </div>
            </details>
          </>}
        </>}
      </div>}
    </div>
  )
}
