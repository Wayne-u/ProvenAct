import type { Citation, RetrievalTrace } from './types'

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  if (init?.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const method = (init?.method || 'GET').toUpperCase()
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
    const csrf = document.cookie.split('; ').find((item) => item.startsWith('rag_csrf='))?.split('=')[1]
    if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  }
  const response = await fetch(`/api${path}`, { ...init, headers, credentials: 'same-origin', signal: init?.signal })
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }))
    const detail = typeof body.detail === 'string' ? body.detail : body.detail?.message || '请求失败'
    throw new ApiError(detail, response.status, body.detail)
  }
  if (response.status === 204) return undefined as T
  if (!response.headers.get('content-type')?.includes('application/json')) {
    throw new Error('API 返回了前端页面，请重启后端服务后重试')
  }
  return response.json()
}

export class ApiError extends Error {
  constructor(message: string, public status: number, public detail?: unknown) {
    super(message)
  }
}

export interface StreamHandlers {
  retrieval?: (trace: RetrievalTrace) => void
  token?: (content: string, replace: boolean) => void
  citations?: (items: Citation[]) => void
  done?: (payload: { message_id: string }) => void
}

export class ChatStreamError extends Error {
  messageId?: string
  locallyRetryable: boolean
  constructor(message: string, messageId?: string, locallyRetryable = false) {
    super(message)
    this.messageId = messageId
    this.locallyRetryable = locallyRetryable
  }
}

export async function streamChat(
  conversationId: string,
  content: string,
  handlers: StreamHandlers,
  settings?: { chat_profile_id?: string; thinking_enabled?: boolean; thinking_effort?: 'low' | 'medium' | 'high' | 'xhigh'; retrieval_folder_ids?: string[]; scope_action?: 'set' | 'inherit' | 'reset' },
): Promise<void> {
  const response = await fetch(`/api/conversations/${conversationId}/messages/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': decodeURIComponent(document.cookie.split('; ').find((item) => item.startsWith('rag_csrf='))?.split('=')[1] || ''),
    },
    credentials: 'same-origin',
    body: JSON.stringify({ content, ...settings }),
  })
  if (!response.ok || !response.body) throw new Error('无法建立流式连接')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    buffer += decoder.decode(value, { stream: !done })
    const blocks = buffer.split('\n\n')
    buffer = blocks.pop() || ''
    for (const block of blocks) {
      const event = block.match(/^event: (.+)$/m)?.[1]
      const raw = block.match(/^data: (.+)$/m)?.[1]
      if (!event || !raw) continue
      const payload = JSON.parse(raw)
      if (event === 'error') throw new ChatStreamError(payload.message, payload.message_id, payload.locally_retryable === true)
      if (event === 'retrieval') handlers.retrieval?.(payload)
      if (event === 'token') handlers.token?.(payload.content, payload.replace === true)
      if (event === 'citations') handlers.citations?.(payload)
      if (event === 'done') handlers.done?.(payload)
    }
    if (done) break
  }
}
