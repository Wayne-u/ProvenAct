import { ChevronDown, ChevronUp, ShieldAlert } from 'lucide-react'
import { useState } from 'react'
import type { ToolApproval } from '../../shared/types'
import { ApprovalCard } from './ApprovalCard'

export function ApprovalPopover({
  approvals,
  onDecision,
  onResetGrants,
  disabled = false,
}: {
  approvals: ToolApproval[]
  onDecision: (approvalId: string, decision: 'once' | 'conversation' | 'reject') => Promise<void>
  onResetGrants: () => Promise<void>
  disabled?: boolean
}) {
  const [open, setOpen] = useState(true)
  const [resetting, setResetting] = useState(false)
  const [resetError, setResetError] = useState('')

  if (!approvals.length) return null

  const resetGrants = async () => {
    if (resetting || disabled) return
    setResetting(true)
    setResetError('')
    try {
      await onResetGrants()
    } catch (reason) {
      setResetError((reason as Error).message)
    } finally {
      setResetting(false)
    }
  }

  return (
    <section className={`approval-popover ${open ? 'open' : ''}`}>
      {open && (
        <div className="approval-popover-panel" role="dialog" aria-label="Shell 命令审批">
          <div className="approval-popover-list">
            {approvals.map((approval) => (
              <ApprovalCard
                key={approval.id}
                approval={approval}
                disabled={disabled}
                onDecision={(decision) => onDecision(approval.id, decision)}
              />
            ))}
          </div>
          <footer>
            {resetError && <span className="tool-error">清除授权失败：{resetError}</span>}
            <button type="button" disabled={disabled || resetting} onClick={() => void resetGrants()}>
              清除本聊天 Shell 授权
            </button>
          </footer>
        </div>
      )}
      <button
        type="button"
        className="approval-popover-toggle"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <ShieldAlert size={15} />
        <span>待批准命令 {approvals.length}</span>
        {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
      </button>
    </section>
  )
}
