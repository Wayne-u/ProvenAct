import { api, getRun, getRunEvents } from '../../shared/api'
import type { ConversationRun, Message, RunEvent } from '../../shared/types'

const activeStatuses = new Set(['queued', 'running', 'waiting_task', 'awaiting_approval', 'canceling'])

export function isActiveRunStatus(status: string) {
  return activeStatuses.has(status)
}

export interface ConversationHistorySnapshot {
  messages: Message[]
  runs: ConversationRun[]
  activeEvents: Array<{ run: ConversationRun; events: RunEvent[] }>
}

export async function loadConversationHistory(conversationId: string): Promise<ConversationHistorySnapshot> {
  const messages = await api<Message[]>(`/conversations/${conversationId}/messages`)
  const runIds = [...new Set(messages.flatMap((message) => message.run_id ? [message.run_id] : []))]
  const runs = await Promise.all(runIds.map(getRun))
  const activeEvents = await Promise.all(runs.filter((run) => isActiveRunStatus(run.status)).map(async (run) => ({
    run,
    events: await getRunEvents(run.id),
  })))
  return { messages, runs, activeEvents }
}
