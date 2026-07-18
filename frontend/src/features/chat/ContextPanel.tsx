import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { previewProjectContext } from '../../shared/api'
import type { ContextBudget, RunReference } from '../../shared/types'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'

function tokenLabel(value: number) {
  if (value < 1000) return `${value}`
  return `${(value / 1000).toFixed(value < 10_000 ? 1 : 0)}K`
}

function BudgetRow({ label, value, total, detail }: { label: string; value: number; total: number; detail?: string }) {
  const width = total ? Math.min(100, value / total * 100) : 0
  return (
    <div className="context-budget-row">
      <div><span>{label}</span><strong>{tokenLabel(value)}</strong></div>
      <i><b style={{ width: `${width}%` }} /></i>
      {detail && <small>{detail}</small>}
    </div>
  )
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

  const loadPreview = useCallback(async () => {
    const currentRequest = ++requestId.current
    if (!profileId) { setPreview(null); setLoading(false); return }
    lastLoaded.current = Date.now()
    setLoading(true)
    setError('')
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
  useEffect(() => {
    if (open && Date.now() - lastLoaded.current > 10_000) void loadPreview()
  }, [loadPreview, open])

  const usedTokens = preview ? preview.input_limit - preview.available_tokens - preview.tool_min_tokens : 0
  const percent = preview?.input_limit ? Math.min(100, Math.round(usedTokens / preview.input_limit * 100)) : 0

  return (
    <>
      <button type="button" className="context-ring" aria-label={`上下文已使用 ${percent}%`} title={profileId ? `上下文已使用 ${percent}%` : '请先选择模型'} style={{ background: `conic-gradient(var(--green) ${percent * 3.6}deg,#dfe5e1 0deg)` }} onClick={() => onOpen(true)} disabled={!profileId}><span>{percent}%</span></button>
      {open && (
        <Modal title="上下文" className="context-modal" onClose={() => onOpen(false)}>
          <div className="context-summary">
            <div><strong>{preview ? tokenLabel(preview.available_tokens) : '—'}</strong><span>当前可用输入</span></div>
            <div><strong>{preview ? tokenLabel(preview.context_window) : '—'}</strong><span>模型窗口</span></div>
            <button type="button" aria-label="刷新上下文预算" onClick={() => void loadPreview()} disabled={loading}><RefreshCw className={loading ? 'spin' : ''} size={15} /></button>
          </div>
          {error && <p className="context-error">{error}</p>}
          {preview && (
            <div className="context-budget-list">
              <BudgetRow label="系统与工具定义" value={preview.system_tokens + preview.tool_schema_tokens} total={preview.context_window} detail={`工具定义 ${tokenLabel(preview.tool_schema_tokens)}`} />
              <BudgetRow label="语义状态" value={preview.semantic_tokens} total={preview.context_window} />
              <BudgetRow label="原始对话" value={preview.history_tokens} total={preview.context_window} />
              <BudgetRow label="工具当前使用" value={preview.tool_current_tokens} total={preview.context_window} detail={`保底 ${tokenLabel(preview.tool_min_tokens)} · 动态上限 ${tokenLabel(preview.tool_hard_tokens)}`} />
              <BudgetRow label="输出预留" value={preview.output_tokens} total={preview.context_window} />
              <BudgetRow label="安全预留" value={preview.safety_tokens} total={preview.context_window} />
            </div>
          )}
          <p className="context-note">内部状态由系统维护，项目目录中不会生成记忆文件。{active ? '工具运行结束后刷新实际数据。' : ''}</p>
        </Modal>
      )}
    </>
  )
}
