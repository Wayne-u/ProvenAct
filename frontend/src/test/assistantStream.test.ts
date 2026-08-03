import { describe, expect, it } from 'vitest'
import { mergeRunEvent, projectAssistantStream } from '../features/chat/assistantStream'
import type { ConversationRun, Message, RunEvent } from '../shared/types'

const message = {
  role: 'assistant', content: '', citations: [], references: [], attachments: [],
} as Message
const run = { status: 'running' } as ConversationRun

function event(id: number, event_type: string, detail = '', status = 'running') {
  return {
    id, event_type, detail, status, title: '', fields: [], citations: [], tool: null,
    created_at: '2026-07-31T00:00:00Z',
  } as RunEvent
}

describe('projectAssistantStream', () => {
  it('keeps only the latest full snapshot in memory', () => {
    const first = event(2, 'assistant_stream_delta', '你')
    const second = event(3, 'assistant_stream_delta', '你好')
    const current = mergeRunEvent(mergeRunEvent({}, 'run-1', first), 'run-1', second)

    expect(current['run-1']).toEqual([second])
    expect(mergeRunEvent(current, 'run-1', second)).toBe(current)
  })

  it('replaces full snapshots instead of appending them', () => {
    const projection = projectAssistantStream(message, run, [
      event(1, 'assistant_stream_started'),
      event(2, 'assistant_stream_delta', '你'),
      event(3, 'assistant_stream_delta', '你好'),
    ])

    expect(projection).toEqual({
      text: '',
      progressText: '',
    })
  })

  it('keeps completed continued narrative as stable progress without showing it as chat', () => {
    const projection = projectAssistantStream(message, run, [
      event(1, 'assistant_stream_started'),
      event(2, 'assistant_stream_delta', '我先读取文件'),
      event(3, 'assistant_stream_finished', '我先读取文件', 'continued'),
    ])

    expect(projection).toEqual({
      text: '',
      progressText: '我先读取文件',
    })
  })

  it('reveals a formal answer only after the stream is classified as an answer', () => {
    const projection = projectAssistantStream(message, run, [
      event(1, 'assistant_stream_started'),
      event(2, 'assistant_stream_delta', '最终'),
      event(3, 'assistant_stream_finished', '最终答案', 'answer'),
    ])

    expect(projection).toEqual({ text: '最终答案', progressText: '' })
  })

  it('lets the authoritative terminal message replace the preview', () => {
    const projection = projectAssistantStream(
      { ...message, content: '最终答案' },
      { ...run, status: 'succeeded' },
      [event(1, 'assistant_stream_delta', '临时答案')],
    )

    expect(projection).toEqual({
      text: '最终答案',
      progressText: '',
    })
  })
})
