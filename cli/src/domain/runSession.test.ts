import {describe, expect, it, vi} from 'vitest'

import type {ChatClient, ConversationRun, RunEvent} from './chat.js'
import {followRun} from './runSession.js'

const timestamp = '2026-07-31T00:00:00Z'

function event(id: number, detail: string): RunEvent {
  return {
    id, event_type: 'assistant_stream_delta', status: 'running', title: '生成回答', detail,
    fields: [], citations: [], tool: null, created_at: timestamp,
  }
}

function completedRun(): ConversationRun {
  return {
    id: 'run-1', conversation_id: 'conversation-1', user_message_id: 'user-1',
    assistant_message_id: 'assistant-1', status: 'succeeded', stage: 'finished',
    generation_id: 'generation-1', context_epoch: 0, context_used_tokens: 1200,
    current_activity: '已完成', model_profile_id: 'profile-1', thinking_effort: 'medium',
    permission_mode: 'ask', agent_mode: 'default', pending_approvals: [], error: null,
  }
}

describe('run session', () => {
  it('refreshes live context from run snapshots 75ms after state-changing events', async () => {
    vi.useFakeTimers()
    let finishStream!: () => void
    const stream = vi.fn((_runId, _afterId, onEvent: (item: RunEvent) => void) => {
      onEvent({...event(1, '压缩完成'), event_type: 'context_compaction_finished'})
      return new Promise<number>((resolve) => { finishStream = () => resolve(1) })
    })
    const run = vi.fn()
      .mockResolvedValueOnce({...completedRun(), status: 'running', context_epoch: 2, context_used_tokens: 42_000})
      .mockResolvedValueOnce(completedRun())
    const client = {stream, run} as unknown as ChatClient
    const snapshots: {contextEpoch?: number; contextUsedTokens?: number}[] = []
    const following = followRun(client, 'run-1', (state) => snapshots.push(state))

    await vi.advanceTimersByTimeAsync(74)
    expect(run).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(snapshots).toContainEqual(expect.objectContaining({contextEpoch: 2, contextUsedTokens: 42_000}))
    finishStream()
    await following
    vi.useRealTimers()
  })

  it('does not refetch the full run for assistant text deltas', async () => {
    vi.useFakeTimers()
    let finishStream!: () => void
    const stream = vi.fn((_runId, _afterId, onEvent: (item: RunEvent) => void) => {
      onEvent(event(1, '正在逐字生成回答'))
      return new Promise<number>((resolve) => { finishStream = () => resolve(1) })
    })
    const run = vi.fn(async () => completedRun())
    const following = followRun({stream, run} as unknown as ChatClient, 'run-1', () => undefined)

    await vi.advanceTimersByTimeAsync(200)
    expect(run).not.toHaveBeenCalled()
    finishStream()
    await following
    expect(run).toHaveBeenCalledOnce()
    vi.useRealTimers()
  })

  it('reconnects with the last durable event cursor', async () => {
    const cursors: number[] = []
    const stream = vi.fn(async (_runId, afterId: number, onEvent: (item: RunEvent) => void) => {
      cursors.push(afterId)
      if (cursors.length === 1) {
        onEvent(event(1, '你'))
        throw new TypeError('socket closed')
      }
      onEvent(event(2, '你好'))
      return 2
    })
    const client = {stream, run: vi.fn(async () => completedRun())} as unknown as ChatClient
    const snapshots: string[] = []

    const run = await followRun(client, 'run-1', (state) => snapshots.push(state.progressText))

    expect(run.status).toBe('succeeded')
    expect(cursors).toEqual([0, 1])
    expect(snapshots).toContain('你好')
  })

  it('pauses for approval and resumes the same run after a decision', async () => {
    let connection = 0
    const stream = vi.fn(async (_runId, _afterId: number, onEvent: (item: RunEvent) => void) => {
      connection += 1
      if (connection === 1) {
        onEvent({...event(1, ''), event_type: 'awaiting_approval', title: '等待批准'})
        return 1
      }
      onEvent(event(2, '已完成'))
      return 2
    })
    const approval = {
      id: 'approval-1', call_id: 'call-1', tool_name: 'shell', status: 'pending', decision: '',
      reason: '命令需要确认', risk_types: ['write'], targets: ['src'], command: 'npm test', cwd: '.',
      permission_requests: [], plan_hash: '', policy_hash: '', can_grant_conversation: false,
    }
    const run = vi.fn()
      .mockResolvedValueOnce({...completedRun(), status: 'awaiting_approval', pending_approvals: [approval]})
      .mockResolvedValueOnce(completedRun())
    const client = {stream, run} as unknown as ChatClient
    const onApproval = vi.fn(async () => undefined)

    await followRun(client, 'run-1', () => undefined, {onApproval})

    expect(onApproval).toHaveBeenCalledOnce()
    expect(stream).toHaveBeenCalledTimes(2)
  })
})
