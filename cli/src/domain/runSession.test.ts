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
    current_activity: '已完成', model_profile_id: 'profile-1', thinking_effort: 'medium',
    permission_mode: 'ask', agent_mode: 'default', pending_approvals: [], error: null,
  }
}

describe('run session', () => {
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

    const run = await followRun(client, 'run-1', (state) => snapshots.push(state.text))

    expect(run.status).toBe('succeeded')
    expect(cursors).toEqual([0, 1])
    expect(snapshots).toContain('你好')
  })
})
