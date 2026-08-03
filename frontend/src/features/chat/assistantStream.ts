import type { ConversationRun, Message, RunEvent } from '../../shared/types'

const terminalStatuses = new Set(['succeeded', 'failed', 'canceled'])

export interface AssistantStreamProjection {
  text: string
  progressText: string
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
  const terminal = terminalStatuses.has(run.status)
  let text = terminal ? message.content : ''
  let progressText = ''
  for (const event of events) {
    if (event.event_type === 'assistant_stream_started') {
      text = ''
    } else if (event.event_type === 'assistant_stream_delta') {
      if (event.status === 'answer') {
        text = event.detail
        progressText = ''
      } else {
        text = ''
        progressText = event.detail
      }
    } else if (event.event_type === 'assistant_stream_finished') {
      if (event.status === 'answer') {
        text = event.detail
        progressText = ''
      } else if (event.status === 'continued') {
        text = ''
        progressText = event.detail
      } else {
        text = ''
      }
    }
  }
  if (terminal && message.content) {
    return { text: message.content, progressText: '' }
  }
  return { text, progressText }
}
