import { Brain, ChevronDown, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { api, previewProjectContext } from '../../shared/api'
import type { ContextBudget, ConversationMemory, MemoryCompactResult, MemoryItem, RunMode, RunReference } from '../../shared/types'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'
type MemoryCategory = keyof Pick<ConversationMemory, 'goals' | 'preferences' | 'constraints' | 'decisions' | 'facts' | 'entities' | 'open_items' | 'outcomes'>

const memoryCategories: Array<{ key: MemoryCategory; label: string }> = [
  { key: 'goals', label: '目标' },
  { key: 'preferences', label: '偏好' },
  { key: 'constraints', label: '约束' },
  { key: 'decisions', label: '决策' },
  { key: 'facts', label: '事实' },
  { key: 'entities', label: '实体' },
  { key: 'open_items', label: '待处理' },
  { key: 'outcomes', label: '成果' },
]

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

function MemoryEntries({ label, items }: { label: string; items: MemoryItem[] }) {
  if (!items.length) return null
  return (
    <section className="memory-category">
      <h4>{label}<span>{items.length}</span></h4>
      {items.map((item) => (
        <article key={`${item.source_message_id}:${item.text}`}>
          <p>{item.text}</p>
          <small>{item.source_role === 'user' ? '用户' : '助手'} · {new Date(item.source_created_at).toLocaleString()} · 消息 {item.source_message_id.slice(0, 8)}</small>
        </article>
      ))}
    </section>
  )
}

export function ContextPanel({
  projectId,
  conversationId,
  profileId,
  thinking,
  mode,
  references,
  open,
  onOpen,
  refreshVersion,
  active,
  onCompact,
}: {
  projectId: string
  conversationId?: string
  profileId: string
  thinking: ThinkingEffort
  mode: RunMode
  references: RunReference[]
  open: boolean
  onOpen: (open: boolean) => void
  refreshVersion: number
  active: boolean
  onCompact: () => Promise<MemoryCompactResult>
}) {
  const [preview, setPreview] = useState<ContextBudget | null>(null)
  const [memory, setMemory] = useState<ConversationMemory | null>(null)
  const [memoryOpen, setMemoryOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [memoryLoading, setMemoryLoading] = useState(false)
  const [compacting, setCompacting] = useState(false)
  const [error, setError] = useState('')
  const [compactStatus, setCompactStatus] = useState('')
  const requestId = useRef(0)
  const memoryRequestId = useRef(0)
  const lastLoaded = useRef(0)
  const scope = useRef(references)
  const compactLock = useRef(false)

  const loadPreview = useCallback(async () => {
    const currentRequest = ++requestId.current
    if (!profileId) { setPreview(null); setLoading(false); return null }
    lastLoaded.current = Date.now()
    setLoading(true)
    setError('')
    try {
      const result = await previewProjectContext(projectId, {
        profile_id: profileId,
        ...(conversationId ? { conversation_id: conversationId } : {}),
        mode,
        thinking_effort: thinking,
        references: scope.current,
      })
      if (currentRequest !== requestId.current) return
      setPreview(result)
      return null
    } catch (loadError) {
      if (currentRequest !== requestId.current) return null
      const failure = loadError as Error
      setError(failure.message)
      return failure
    } finally {
      if (currentRequest === requestId.current) setLoading(false)
    }
  }, [conversationId, mode, profileId, projectId, thinking])

  const loadMemory = useCallback(async () => {
    if (!conversationId) return null
    const currentRequest = ++memoryRequestId.current
    setMemoryLoading(true)
    setError('')
    try {
      const result = await api<ConversationMemory>(`/conversations/${conversationId}/memory`)
      if (currentRequest === memoryRequestId.current) setMemory(result)
      return null
    } catch (loadError) {
      if (currentRequest !== memoryRequestId.current) return null
      const failure = loadError as Error
      setError(failure.message)
      return failure
    } finally {
      if (currentRequest === memoryRequestId.current) setMemoryLoading(false)
    }
  }, [conversationId])

  useEffect(() => { scope.current = references }, [references])
  useEffect(() => { void loadPreview() }, [loadPreview, refreshVersion])
  useEffect(() => {
    memoryRequestId.current += 1
    setMemory(null)
    setMemoryOpen(false)
    setCompactStatus('')
  }, [conversationId])
  useEffect(() => {
    if (open && Date.now() - lastLoaded.current > 10_000) void loadPreview()
  }, [loadPreview, open])

  const usedTokens = preview
    ? preview.input_limit - preview.available_tokens - preview.tool_min_tokens
    : 0
  const percent = preview?.input_limit
    ? Math.min(100, Math.round(usedTokens / preview.input_limit * 100))
    : 0
  const hasMemory = useMemo(
    () => Boolean(memory && memoryCategories.some(({ key }) => memory[key].length)),
    [memory],
  )

  const toggleMemory = () => {
    const next = !memoryOpen
    setMemoryOpen(next)
    if (next && !memory) void loadMemory()
  }
  const compact = async () => {
    if (compactLock.current) return
    compactLock.current = true
    setCompactStatus('')
    setCompacting(true)
    try {
      const result = await onCompact()
      const labels = { compacted: '已更新记忆并压缩历史', refreshed: '已刷新记忆', not_needed: '当前无需更新' }
      setCompactStatus(labels[result.status])
      const previewError = await loadPreview()
      const memoryError = memoryOpen ? await loadMemory() : null
      const refreshError = previewError || memoryError
      if (refreshError) setError(`记忆已更新，但上下文显示刷新失败：${refreshError.message}`)
    } catch (compactError) {
      setError((compactError as Error).message)
    } finally {
      compactLock.current = false
      setCompacting(false)
    }
  }

  return (
    <>
      <button
        type="button"
        className="context-ring"
        aria-label={`上下文已使用 ${percent}%`}
        title={profileId ? `上下文已使用 ${percent}%` : '请先选择模型'}
        style={{ background: `conic-gradient(var(--green) ${percent * 3.6}deg,#dfe5e1 0deg)` }}
        onClick={() => onOpen(true)}
        disabled={!profileId}
      ><span>{percent}%</span></button>
      {open && (
        <Modal title="上下文与记忆" className="context-modal" onClose={() => onOpen(false)}>
          <div className="context-summary">
            <div><strong>{preview ? tokenLabel(preview.available_tokens) : '—'}</strong><span>当前可用输入</span></div>
            <div><strong>{preview ? tokenLabel(preview.context_window) : '—'}</strong><span>模型窗口</span></div>
            <button type="button" aria-label="刷新上下文预算" onClick={() => void loadPreview()} disabled={loading}><RefreshCw className={loading ? 'spin' : ''} size={15} /></button>
          </div>
          {error && <p className="context-error">{error}</p>}
          {preview && (
            <div className="context-budget-list">
              <BudgetRow label="系统与工具定义" value={preview.system_tokens + preview.tool_schema_tokens} total={preview.context_window} detail={`工具定义 ${tokenLabel(preview.tool_schema_tokens)}`} />
              <BudgetRow label="结构化记忆" value={preview.memory_tokens} total={preview.context_window} />
              <BudgetRow label="最近对话" value={preview.history_tokens} total={preview.context_window} />
              <BudgetRow label="工具当前使用" value={preview.tool_current_tokens} total={preview.context_window} detail={`保底 ${tokenLabel(preview.tool_min_tokens)} · 动态上限 ${tokenLabel(preview.tool_hard_tokens)}`} />
              <BudgetRow label="输出预留" value={preview.output_tokens} total={preview.context_window} />
              <BudgetRow label="安全预留" value={preview.safety_tokens} total={preview.context_window} />
            </div>
          )}
          <p className="context-note">不统计未发送草稿；发送后按真实输入校验。{active ? '工具运行期间不实时轮询，结束后刷新实际数据。' : ''}{mode === 'deep_research' ? 'Deep Research 各阶段独立分配上下文；此处只显示入口限制，实际消耗见运行披露。' : ''}</p>
          <div className="memory-head">
            <button type="button" className="memory-toggle" aria-expanded={memoryOpen} onClick={toggleMemory} disabled={!conversationId}>
              <Brain size={15} /><span>记忆详情</span>{memory && <small>{tokenLabel(memory.token_count)} / {tokenLabel(memory.token_limit)}</small>}<ChevronDown size={14} />
            </button>
            <button type="button" onClick={() => void compact()} disabled={!conversationId || active || compacting}>{compacting ? '更新中…' : '立即更新记忆'}</button>
          </div>
          {compactStatus && <p className="context-status">{compactStatus}</p>}
          {memoryOpen && (
            <div className="memory-details">
              <div className="memory-actions"><span>{memoryLoading && !memory ? '正在加载记忆…' : memory?.boundary_message_id ? '已有压缩边界' : '尚未压缩历史'}</span><button type="button" onClick={() => void loadMemory()} disabled={memoryLoading}>{memoryLoading ? '加载中…' : '刷新显示'}</button></div>
              {memory && !hasMemory && <p className="memory-empty">当前没有需要长期保留的信息。</p>}
              {memoryCategories.map(({ key, label }) => memory ? <MemoryEntries key={key} label={label} items={memory[key]} /> : null)}
            </div>
          )}
        </Modal>
      )}
    </>
  )
}
