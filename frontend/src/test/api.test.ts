import { afterEach, describe, expect, it, vi } from 'vitest'
import { streamRun } from '../shared/api'
import type { RunEvent } from '../shared/types'

describe('streamRun', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('parses CRLF SSE blocks and returns the last resumable event id', async () => {
    const first = { id: 4, event_type: 'stage', status: 'running', title: '开始', detail: '', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:00Z' }
    const second = { ...first, id: 5, event_type: 'done', status: 'succeeded', title: '完成' }
    const body = `event: stage\r\ndata: ${JSON.stringify(first)}\r\n\r\nevent: done\r\ndata: ${JSON.stringify(second)}\r\n\r\n`
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })))
    const received: RunEvent[] = []

    const lastId = await streamRun('run-1', 3, (event) => received.push(event), new AbortController().signal)

    expect(received.map((event) => event.id)).toEqual([4, 5])
    expect(lastId).toBe(5)
  })
})
