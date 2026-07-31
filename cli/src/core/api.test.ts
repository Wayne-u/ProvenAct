import {afterEach, describe, expect, it, vi} from 'vitest'

import {ApiClient, ApiContractError} from './api.js'
import type {SessionStore} from './credentials.js'
import type {SessionCookies} from './schemas.js'

class MemorySessions implements SessionStore {
  value?: SessionCookies

  async read() { return this.value }
  async write(value: SessionCookies) { this.value = value }
  async clear() { this.value = undefined }
}

afterEach(() => vi.unstubAllGlobals())

describe('ApiClient', () => {
  it('captures login cookies and applies CSRF to mutations', async () => {
    const sessions = new MemorySessions()
    const requests: RequestInit[] = []
    const fetchMock = vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      requests.push(init ?? {})
      if (requests.length === 1) {
        const headers = new Headers()
        headers.append('Set-Cookie', 'rag_session=session-value; Path=/; HttpOnly')
        headers.append('Set-Cookie', 'rag_csrf=csrf-value; Path=/')
        return new Response(JSON.stringify({
          username: 'admin', is_admin: true, must_change_password: false,
        }), {status: 200, headers})
      }
      return new Response(null, {status: 204})
    })
    vi.stubGlobal('fetch', fetchMock)
    const client = new ApiClient('http://127.0.0.1:8000/api/', sessions, 'origin')

    await client.login('admin', 'secret')
    await client.logout()

    expect(sessions.value).toBeUndefined()
    expect(new Headers(requests[0]?.headers).get('X-Origin-Token')).toBe('origin')
    const logoutHeaders = new Headers(requests[1]?.headers)
    expect(logoutHeaders.get('Cookie')).toContain('rag_session=session-value')
    expect(logoutHeaders.get('X-CSRF-Token')).toBe('csrf-value')
  })

  it('validates the public health contract without reading credentials', async () => {
    const sessions = new MemorySessions()
    const read = vi.spyOn(sessions, 'read')
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      app_version: '0.1.0',
      api_protocol_version: 1,
      status: 'ok',
      database: true,
      chat_model: 'mimo-v2.5',
      rag_state: 'disabled',
      rag_error: '',
    }), {status: 200, headers: {'Content-Type': 'application/json'}})))

    const health = await new ApiClient('http://127.0.0.1:8000/api', sessions).health()

    expect(health.api_protocol_version).toBe(1)
    expect(read).not.toHaveBeenCalled()
  })

  it('reports incompatible responses without leaking validation internals', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({status: 'ok'}), {
      status: 200,
      headers: {'Content-Type': 'application/json'},
    })))

    await expect(new ApiClient(
      'http://127.0.0.1:8000/api',
      new MemorySessions(),
    ).health()).rejects.toThrow(ApiContractError)
  })

  it('preserves the event-stream accept header on authenticated fetches', async () => {
    const sessions = new MemorySessions()
    sessions.value = {rag_session: 'session', rag_csrf: 'csrf'}
    let headers = new Headers()
    vi.stubGlobal('fetch', vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      headers = new Headers(init?.headers)
      return new Response(null, {status: 204})
    }))

    await new ApiClient('http://127.0.0.1:8000/api', sessions).fetch('/runs/1/stream', {
      headers: {Accept: 'text/event-stream'},
    })

    expect(headers.get('Accept')).toBe('text/event-stream')
    expect(headers.get('Cookie')).toContain('rag_session=session')
  })
})
