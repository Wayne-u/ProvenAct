import type { ConversationRun, Message, RunEvent } from '../../shared/types'

const terminalStatuses = new Set(['succeeded', 'failed', 'canceled'])

export interface AssistantStreamProjection {
  text: string
  streaming: boolean
  hasEvents: boolean
}

export function mergeRunEvent(
  current: Record<string, RunEvent[]>,
  runId: string,
  event: RunEvent,
): Record<string, RunEvent[]> {
  const prior = current[runId] || []
  if (prior.some((item) => item.id === event.id)) return current
  const retained = event.event_type === 'assistant_stream_delta'
    ? prior.filter((item) => item.event_type !== 'assistant_stream_delta')
    : prior
  return { ...current, [runId]: [...retained, event] }
}

export function projectAssistantStream(
  message: Message,
  run: ConversationRun,
  events: RunEvent[],
): AssistantStreamProjection {
  let text = message.content
  let streaming = false
  let hasEvents = false
  for (const event of events) {
    if (event.event_type === 'assistant_stream_started') {
      hasEvents = true
      text = ''
      streaming = true
    } else if (event.event_type === 'assistant_stream_delta') {
      hasEvents = true
      text = event.detail
      streaming = true
    } else if (event.event_type === 'assistant_stream_finished') {
      hasEvents = true
      streaming = false
      text = event.status === 'continued' ? '' : event.detail
    }
  }
  if (terminalStatuses.has(run.status) && message.content) {
    return { text: message.content, streaming: false, hasEvents }
  }
  return { text, streaming, hasEvents }
}
