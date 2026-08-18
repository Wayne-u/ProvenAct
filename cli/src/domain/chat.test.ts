import {describe, expect, it, vi} from 'vitest'

import type {ApiClient} from '../core/api.js'
import {ChatClient, consumeSse, parseReference, type RunEvent} from './chat.js'
import {projectAssistantText} from './runSession.js'

function event(id: number, eventType: string, detail = '', status = 'running'): RunEvent {
  return {
    id,
    event_type: eventType,
    status,
    title: '生成回答',
    detail,
    fields: [],
    citations: [],
    tool: null,
    created_at: '2026-07-31T00:00:00Z',
  }
}

describe('chat stream protocol', () => {
  it('parses fragmented SSE blocks and ignores the replayed cursor', async () => {
    const encoder = new TextEncoder()
    const payload = [
      `id: 2\nevent: assistant_stream_delta\ndata: ${JSON.stringify(event(2, 'assistant_stream_delta', '你'))}\n\n`,
      `id: 3\nevent: assistant_stream_delta\ndata: ${JSON.stringify(event(3, 'assistant_stream_delta', '你好'))}\n\n`,
    ].join('')
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(payload.slice(0, 37)))
        controller.enqueue(encoder.encode(payload.slice(37)))
        controller.close()
      },
    })
    const received: RunEvent[] = []

    const cursor = await consumeSse(stream, 2, (item) => received.push(item))

    expect(cursor).toBe(3)
    expect(received.map((item) => item.detail)).toEqual(['你好'])
  })

  it('replaces assistant snapshots instead of appending them', () => {
    const first = projectAssistantText({text: '', progressText: ''}, event(1, 'assistant_stream_delta', '你', 'streaming'))
    const second = projectAssistantText(first, event(2, 'assistant_stream_delta', '你好', 'streaming'))
    const continued = projectAssistantText(second, event(3, 'assistant_stream_finished', '你好', 'continued'))
    const answer = projectAssistantText(continued, event(4, 'assistant_stream_delta', '最终回答', 'answer'))
    expect(first).toEqual({text: '', progressText: '你'})
    expect(second).toEqual({text: '', progressText: '你好'})
    expect(continued).toEqual({text: '', progressText: '你好'})
    expect(answer).toEqual({text: '最终回答', progressText: ''})
  })

  it('parses workspace and knowledge references explicitly', () => {
    expect(parseReference('src/app.ts')).toEqual({kind: 'workspace_path', path: 'src/app.ts'})
    expect(parseReference('kb:docs')).toEqual({kind: 'knowledge_base', knowledge_base_id: 'docs'})
    expect(parseReference('folder:docs:api')).toEqual({
      kind: 'knowledge_folder', knowledge_base_id: 'docs', folder_id: 'api',
    })
  })

  it('uses the existing checkpoint endpoints for rollback and fork', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.rollback('run-1', 'both')
    await client.fork('run-1')

    expect(request).toHaveBeenNthCalledWith(1, '/runs/run-1/rollback', expect.anything(), {
      method: 'POST', body: JSON.stringify({mode: 'both'}),
    })
    expect(request).toHaveBeenNthCalledWith(2, '/runs/run-1/fork', expect.anything(), {method: 'POST'})
  })

  it('loads persisted run events for conversation history', async () => {
    const request = vi.fn(async () => [])
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.events('run-1')

    expect(request).toHaveBeenCalledWith('/runs/run-1/events', expect.anything())
  })

  it('sends manually selected skills in the run payload', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.createRun('conversation-1', {
      content: '检查入口', profileId: 'profile-1', thinkingEffort: 'medium', permissionMode: 'ask',
      agentMode: 'default', references: [], files: [], requestedSkill: 'review-code',
    })

    const body = request.mock.calls[0]?.[2]?.body
    expect(body).toBeInstanceOf(FormData)
    expect(JSON.parse((body as FormData).get('payload') as string)).toMatchObject({
      requested_skill: 'review-code', skill_arguments: '检查入口',
    })
  })

  it('uses the existing conversation settings and maintenance endpoints', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.createConversation('project-1', 'CLI 会话', 'profile-1', {
      thinkingEffort: 'high', permissionMode: 'auto', agentMode: 'plan',
    })
    await client.clearConversation('conversation-1')
    await client.compactConversation('conversation-1')

    expect(request).toHaveBeenNthCalledWith(1, '/projects/project-1/conversations', expect.anything(), {
      method: 'POST',
      body: JSON.stringify({
        title: 'CLI 会话', chat_profile_id: 'profile-1', thinking_enabled: true,
        thinking_effort: 'high', permission_mode: 'auto', agent_mode: 'plan',
      }),
    })
    expect(request).toHaveBeenNthCalledWith(2, '/conversations/conversation-1/messages', expect.anything(), {method: 'DELETE'})
    expect(request).toHaveBeenNthCalledWith(3, '/conversations/conversation-1/compact', expect.anything(), {method: 'POST'})
  })

  it('starts manual shell runs without an agent payload', async () => {
    const request = vi.fn(async () => ({}))
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.createShell('conversation-1', 'git status')

    expect(request).toHaveBeenCalledWith('/conversations/conversation-1/shell', expect.anything(), {
      method: 'POST', body: JSON.stringify({command: 'git status'}),
    })
  })

  it('loads authoritative rewind checkpoints for a conversation', async () => {
    const request = vi.fn(async () => [])
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.checkpoints('conversation-1')

    expect(request).toHaveBeenCalledWith('/conversations/conversation-1/checkpoints', expect.anything())
  })

  it('uses the current-conversation background task endpoints', async () => {
    const request = vi.fn(async () => [])
    const client = new ChatClient({request} as unknown as ApiClient)

    await client.tasks('conversation-1')
    await client.taskOutput('conversation-1', 'task-1', 128)
    await client.stopTask('conversation-1', 'task-1')

    expect(request).toHaveBeenNthCalledWith(1, '/conversations/conversation-1/tasks', expect.anything())
    expect(request).toHaveBeenNthCalledWith(2, '/conversations/conversation-1/tasks/task-1/output?before=128', expect.anything())
    expect(request).toHaveBeenNthCalledWith(3, '/conversations/conversation-1/tasks/task-1/stop', expect.anything(), {method: 'POST'})
  })

  it('loads complete tool output only when details request it', async () => {
    const fetch = vi.fn(async () => new Response('完整输出'))
    const client = new ChatClient({fetch} as unknown as ApiClient)

    await expect(client.toolOutput('tool-1')).resolves.toBe('完整输出')

    expect(fetch).toHaveBeenCalledWith('/tool-executions/tool-1/output', {headers: {Accept: 'text/plain'}})
  })
})
