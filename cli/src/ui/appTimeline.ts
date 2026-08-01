import type {AgentMode} from '../core/config.js'
import type {Message, RunEvent} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import type {TranscriptItem} from './Transcript.js'

function keepEvent(event: RunEvent): boolean {
  return event.event_type === 'tool_finished'
    || event.event_type === 'assistant_note'
    || event.event_type === 'skill_activated'
    || event.event_type === 'approval_resolved'
    || event.event_type.startsWith('context_compaction')
}

function eventItems(runId: string, events: RunEvent[]): TranscriptItem[] {
  return events.filter(keepEvent).map((event) => ({kind: 'event', id: `${runId}-event-${event.id}`, event}))
}

export function messageItems(
  messages: Message[], events: Record<string, RunEvent[]> = {}, mode: AgentMode = 'default',
): TranscriptItem[] {
  const usedRuns = new Set<string>()
  const items = messages.flatMap<TranscriptItem>((message) => {
    const item: TranscriptItem = {
      kind: 'message', id: `message-${message.id}`, message,
      ...(message.role === 'user' ? {mode} : {}),
    }
    if (message.role !== 'assistant' || !message.run_id) return [item]
    usedRuns.add(message.run_id)
    return [...eventItems(message.run_id, events[message.run_id] ?? []), item]
  })
  for (const [runId, runEvents] of Object.entries(events)) {
    if (!usedRuns.has(runId)) items.push(...eventItems(runId, runEvents))
  }
  return items
}

export function retainedEvent(state: StreamState): TranscriptItem | undefined {
  const event = state.event
  if (!event) return undefined
  return keepEvent(event) ? {kind: 'event', id: `${state.runId}-event-${event.id}`, event} : undefined
}
