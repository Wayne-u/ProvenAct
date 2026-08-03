import type { ConversationRun, Message, RunEvent } from '../../shared/types'

const terminalStatuses = new Set(['succeeded', 'failed', 'canceled'])

export interface AssistantStreamProjection {
  text: string
  progressText: string
  progressStreaming: boolean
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
  let progressText = terminal ? '' : message.content
  let progressStreaming = false
  for (const event of events) {
    if (event.event_type === 'assistant_stream_started') {
      progressText = ''
      progressStreaming = true
    } else if (event.event_type === 'assistant_stream_delta') {
      progressText = event.detail
      progressStreaming = true
    } else if (event.event_type === 'assistant_stream_finished') {
      progressStreaming = false
      if (event.status === 'answer') {
        text = event.detail
        progressText = ''
      } else if (event.status === 'continued') {
        progressText = event.detail
      } else {
        progressText = ''
      }
    }
  }
  if (terminal && message.content) {
    return { text: message.content, progressText: '', progressStreaming: false }
  }
  return { text, progressText, progressStreaming }
}
