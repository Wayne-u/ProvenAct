import {setTimeout as delay} from 'node:timers/promises'

import {ApiNetworkError} from '../core/api.js'
import {ChatClient, terminalRunStatuses, type ConversationRun, type RunEvent} from './chat.js'

export interface StreamState {
  runId: string
  cursor: number
  text: string
  progressText: string
  status: string
  activity: string
  contextEpoch?: number
  contextUsedTokens?: number
  generationId?: string
  event?: RunEvent
}

interface FollowRunOptions {
  signal?: AbortSignal
  onApproval?: (run: ConversationRun) => Promise<void>
}

export class ApprovalRequiredError extends Error {
  constructor(readonly run: ConversationRun) {
    super('运行正在等待命令批准')
  }
}

export class RunFailedError extends Error {}

function shouldRefreshRun(event: RunEvent): boolean {
  if (event.event_type === 'assistant_stream_started' || event.event_type === 'assistant_stream_delta') return false
  return !event.event_type.startsWith('tool_') || event.event_type === 'tool_finished'
}

export interface AssistantStreamText {
  text: string
  progressText: string
}

export function projectAssistantText(current: AssistantStreamText, event: RunEvent): AssistantStreamText {
  if (event.event_type === 'assistant_stream_started') return {text: '', progressText: current.progressText}
  if (event.event_type === 'assistant_stream_delta') {
    return event.status === 'answer'
      ? {text: event.detail, progressText: ''}
      : {text: '', progressText: event.detail}
  }
  if (event.event_type === 'assistant_stream_finished') {
    if (event.status === 'answer') return {text: event.detail, progressText: ''}
    if (event.status === 'continued') return {text: '', progressText: event.detail}
    return {text: '', progressText: ''}
  }
  return current
}

export async function followRun(
  client: ChatClient,
  runId: string,
  onUpdate: (state: StreamState) => void,
  options: FollowRunOptions = {},
): Promise<ConversationRun> {
  const {signal, onApproval} = options
  let cursor = 0
  let assistant: AssistantStreamText = {text: '', progressText: ''}
  let reconnects = 0
  while (!signal?.aborted) {
    const previousCursor = cursor
    const streamController = new AbortController()
    const abort = () => streamController.abort()
    signal?.addEventListener('abort', abort, {once: true})
    let approvalEvent = false
    let disconnected = false
    let snapshotTimer: ReturnType<typeof setTimeout> | undefined
    let acceptSnapshot = true
    try {
      const streamedCursor = await client.stream(runId, cursor, (event) => {
        cursor = Math.max(cursor, event.id)
        assistant = projectAssistantText(assistant, event)
        approvalEvent ||= event.event_type === 'awaiting_approval'
        onUpdate({runId, cursor: event.id, ...assistant, status: event.status, activity: event.title, event})
        if (shouldRefreshRun(event)) {
          clearTimeout(snapshotTimer)
          snapshotTimer = setTimeout(() => {
            void client.run(runId).then((run) => {
              if (acceptSnapshot) onUpdate({
                runId, cursor, ...assistant, status: run.status, activity: run.current_activity,
                contextEpoch: run.context_epoch, contextUsedTokens: run.context_used_tokens,
                ...(run.generation_id ? {generationId: run.generation_id} : {}),
              })
            }).catch(() => { if (acceptSnapshot) streamController.abort() })
          }, 75)
        }
        if (approvalEvent) streamController.abort()
      }, streamController.signal)
      cursor = Math.max(cursor, streamedCursor)
    } catch (error) {
      if (signal?.aborted) throw signal.reason ?? error
      if (!approvalEvent && !(error instanceof ApiNetworkError) && !(error instanceof TypeError) && (error as Error).name !== 'AbortError') {
        throw error
      }
      disconnected = !approvalEvent
    } finally {
      acceptSnapshot = false
      clearTimeout(snapshotTimer)
      signal?.removeEventListener('abort', abort)
    }
    if (cursor > previousCursor) reconnects = 0
    if (disconnected) {
      reconnects += 1
      if (reconnects > 5) throw new ApiNetworkError('运行事件流连续中断，未能恢复')
      await delay(400, undefined, {signal})
      continue
    }
    let run: ConversationRun
    try {
      run = await client.run(runId)
    } catch (error) {
      if (!(error instanceof ApiNetworkError)) throw error
      reconnects += 1
      if (reconnects > 5) throw new ApiNetworkError('运行状态连续读取失败，未能恢复')
      await delay(400, undefined, {signal})
      continue
    }
    onUpdate({
      runId, cursor, ...assistant, status: run.status, activity: run.current_activity,
      contextEpoch: run.context_epoch, contextUsedTokens: run.context_used_tokens,
      ...(run.generation_id ? {generationId: run.generation_id} : {}),
    })
    if (run.status === 'awaiting_approval') {
      if (!onApproval) throw new ApprovalRequiredError(run)
      await onApproval(run)
      reconnects = 0
      continue
    }
    if (terminalRunStatuses.has(run.status)) return run
    reconnects += 1
    if (reconnects > 5) throw new ApiNetworkError('运行事件流连续中断，未能恢复')
    await delay(400, undefined, {signal})
  }
  throw signal?.reason ?? new Error('运行已中止')
}
