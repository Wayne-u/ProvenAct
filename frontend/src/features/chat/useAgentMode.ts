import { useEffect, useMemo, useState } from 'react'
import type { AgentMode, Conversation, ConversationRun } from '../../shared/types'

export function useAgentMode(
  conversation: Conversation | null,
  runs: Record<string, ConversationRun>,
  persist: (mode: AgentMode) => Promise<boolean>,
) {
  const [mode, setMode] = useState<AgentMode>('default')

  useEffect(() => {
    setMode(conversation?.agent_mode ?? 'default')
  }, [conversation?.agent_mode, conversation?.id])

  const changeMode = async (next: AgentMode) => {
    if (next === mode) return true
    const previous = mode
    setMode(next)
    if (!conversation) return true
    const saved = await persist(next)
    if (!saved) setMode(previous)
    return saved
  }

  const latestRun = useMemo(
    () => Object.values(runs)
      .filter((run) => run.conversation_id === conversation?.id)
      .reduce<ConversationRun | undefined>((latest, run) => (
        !latest || run.created_at > latest.created_at ? run : latest
      ), undefined),
    [conversation?.id, runs],
  )
  const planCompleted = mode === 'plan'
    && latestRun?.agent_mode === 'plan'
    && latestRun.status === 'succeeded'

  return { agentMode: mode, changeAgentMode: changeMode, planCompleted }
}
