import {z} from 'zod'

import type {SessionStore} from './credentials.js'
import {
  authUserSchema,
  healthSchema,
  sessionCookiesSchema,
  type AuthUser,
  type Health,
  type SessionCookies,
} from './schemas.js'

interface ErrorPayload {
  detail?: string | {code?: string; message?: string; request_id?: string}
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly requestId = '',
  ) {
    super(message)
  }
}

export class ApiNetworkError extends Error {}
export class ApiContractError extends Error {}

function cookiesFromResponse(headers: Headers): Partial<SessionCookies> {
  const getSetCookie = (headers as Headers & {getSetCookie?: () => string[]}).getSetCookie
  if (!getSetCookie) throw new Error('当前 Node.js 不支持安全读取 Set-Cookie，请使用 Node.js 22.12 或更高版本')
  const cookies: Record<string, string> = {}
  for (const value of getSetCookie.call(headers)) {
    const [pair] = value.split(';', 1)
    const separator = pair?.indexOf('=') ?? -1
    if (separator <= 0 || !pair) continue
    const name = pair.slice(0, separator)
    if (name === 'rag_session' || name === 'rag_csrf') {
      cookies[name] = pair.slice(separator + 1)
    }
  }
  return cookies
}

async function responseError(response: Response): Promise<ApiError> {
  let payload: ErrorPayload = {}
  try {
    payload = await response.json() as ErrorPayload
  } catch {
    // The status and request id remain authoritative when the body is not JSON.
  }
  const detail = payload.detail
  const message = typeof detail === 'string' ? detail : detail?.message ?? `HTTP ${response.status}`
  const code = typeof detail === 'object' ? detail.code ?? `http_${response.status}` : `http_${response.status}`
  const requestId = typeof detail === 'object'
    ? detail.request_id ?? response.headers.get('x-request-id') ?? ''
    : response.headers.get('x-request-id') ?? ''
  return new ApiError(message, response.status, code, requestId)
}

export class ApiClient {
  readonly baseUrl: string

  constructor(
    baseUrl: string,
    private readonly sessions: SessionStore,
    private readonly originToken = '',
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, '')
  }

  async fetch(path: string, init: RequestInit = {}, authenticated = true): Promise<Response> {
    const session = authenticated ? await this.sessions.read() : undefined
    const headers = new Headers(init.headers)
    if (!headers.has('Accept')) headers.set('Accept', 'application/json')
    if (this.originToken) headers.set('X-Origin-Token', this.originToken)
    if (session) {
      headers.set('Cookie', `rag_session=${session.rag_session}; rag_csrf=${session.rag_csrf}`)
      if (init.method && !['GET', 'HEAD'].includes(init.method.toUpperCase())) {
        headers.set('X-CSRF-Token', session.rag_csrf)
      }
    }
    if (init.body && typeof init.body === 'string' && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json')
    }
    let response: Response
    try {
      response = await fetch(`${this.baseUrl}${path}`, {...init, headers})
    } catch (error) {
      throw new ApiNetworkError(`无法连接 Local RAG：${(error as Error).message}`, {cause: error})
    }
    if (!response.ok) throw await responseError(response)
    return response
  }

  async request<T>(
    path: string,
    schema: z.ZodType<T>,
    init: RequestInit = {},
    authenticated = true,
  ): Promise<T> {
    const response = await this.fetch(path, init, authenticated)
    try {
      if (response.status === 204) return schema.parse(undefined)
      return schema.parse(await response.json())
    } catch (error) {
      if (error instanceof z.ZodError) {
        throw new ApiContractError(`服务响应与 CLI 契约不兼容：${path}`, {cause: error})
      }
      throw error
    }
  }

  health(): Promise<Health> {
    return this.request('/health', healthSchema, {}, false)
  }

  async login(username: string, password: string): Promise<AuthUser> {
    const response = await fetch(`${this.baseUrl}/auth/login`, {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        ...(this.originToken ? {'X-Origin-Token': this.originToken} : {}),
      },
      body: JSON.stringify({username, password}),
    }).catch((error: unknown) => {
      throw new ApiNetworkError(`无法连接 Local RAG：${(error as Error).message}`, {cause: error})
    })
    if (!response.ok) throw await responseError(response)
    let cookies: SessionCookies
    let user: AuthUser
    try {
      cookies = sessionCookiesSchema.parse(cookiesFromResponse(response.headers))
      user = authUserSchema.parse(await response.json())
    } catch (error) {
      if (error instanceof z.ZodError) {
        throw new ApiContractError('登录响应与 CLI 契约不兼容', {cause: error})
      }
      throw error
    }
    await this.sessions.write(cookies)
    return user
  }

  me(): Promise<AuthUser> {
    return this.request('/auth/me', authUserSchema)
  }

  changePassword(currentPassword: string, newPassword: string): Promise<AuthUser> {
    return this.request('/auth/change-password', authUserSchema, {
      method: 'POST',
      body: JSON.stringify({current_password: currentPassword, new_password: newPassword}),
    })
  }

  async logout(): Promise<void> {
    try {
      await this.request('/auth/logout', z.undefined(), {method: 'POST'})
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error
    } finally {
      await this.sessions.clear()
    }
  }
}
