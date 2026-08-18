import {basename} from 'node:path'

import type {AgentMode} from '../core/config.js'
import type {Message, RunEvent, RunReference} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import type {ResourceItem} from '../domain/resources.js'
import type {TranscriptItem} from './Transcript.js'

function keepEvent(event: RunEvent): boolean {
  return event.event_type === 'tool_finished'
    || event.event_type === 'manual_shell_finished'
    || event.event_type === 'assistant_note'
    || event.event_type === 'skill_activated'
    || event.event_type === 'approval_resolved'
    || event.event_type === 'guidance_applied'
    || (event.event_type === 'done' && event.status === 'canceled')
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
      ...(message.role === 'user' ? {mode: message.run_kind === 'manual_shell' ? 'shell' : mode} : {}),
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

export function composerHistory(items: TranscriptItem[], inputMode: 'chat' | 'shell'): string[] {
  return items.flatMap((item) => {
    if (item.kind !== 'message' || item.message.role !== 'user') return []
    const shell = item.mode === 'shell' || item.message.run_kind === 'manual_shell'
    if ((inputMode === 'shell') !== shell) return []
    const value = shell ? item.message.content.replace(/^!\s?/u, '') : item.message.content
    return value.trim() ? [value] : []
  })
}

export function optimisticUserMessage(
  id: string,
  content: string,
  files: string[],
  references: RunReference[],
  resources: ResourceItem[],
): Message {
  return {
    id, role: 'user', content, citations: [], model_label: '', status: 'queued', error: null,
    references: references.map((reference) => ({
      ...reference,
      display_name: resources.find((item) => (
        item.kind === 'reference' && JSON.stringify(item.reference) === JSON.stringify(reference)
      ))?.label,
    })),
    attachments: files.map((path, ordinal) => ({
      id: `${id}-file-${ordinal}`, ordinal,
      display_name: resources.find((item) => item.kind === 'file' && item.path === path)?.label ?? basename(path),
      mime_type: 'application/octet-stream', size_bytes: 0,
      is_image: /\.(?:avif|bmp|gif|jpe?g|png|webp)$/iu.test(path),
    })),
    run_id: null, run_status: null, created_at: new Date().toISOString(),
    run_kind: null,
  }
}
