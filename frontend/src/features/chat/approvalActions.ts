import type { Dispatch, SetStateAction } from 'react'
import { api } from '../../shared/api'
import type { ConversationRun } from '../../shared/types'

type ApprovalDecision = 'once' | 'conversation' | 'reject'
type RunAction = (
  key: string,
  label: string,
  action: () => Promise<void>,
  options?: { rethrow?: boolean },
) => Promise<boolean>

export function approvalActions(
  conversationId: string | undefined,
  setRuns: Dispatch<SetStateAction<Record<string, ConversationRun>>>,
  runAction: RunAction,
) {
  const decideApproval = async (
    run: ConversationRun,
    approvalId: string,
    decision: ApprovalDecision,
  ) => {
    await runAction(`approval:${approvalId}`, '提交审批', async () => {
      const updated = await api<ConversationRun>(`/runs/${run.id}/approvals/${approvalId}`, {
        method: 'POST',
        body: JSON.stringify({ decision }),
      })
      setRuns((current) => ({ ...current, [updated.id]: updated }))
    }, { rethrow: true })
  }

  const resetShellGrants = async () => {
    if (!conversationId) return
    await runAction('reset-shell-grants', '清除 Shell 授权', async () => {
      await api(`/conversations/${conversationId}/shell-grants/reset`, { method: 'POST' })
    }, { rethrow: true })
  }

  return { decideApproval, resetShellGrants }
}
