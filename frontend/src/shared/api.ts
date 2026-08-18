import type {
  ContextBudget,
  ConversationRun,
  FollowUp,
  FollowUpWriteInput,
  ModelProfile,
  ProjectDirectoryListing,
  RunAccepted,
  RunCreateInput,
  RunEvent,
  RuntimeTask,
  RuntimeTaskOutput,
  RunReference,
  WorkspaceBrowse,
} from './types'

let modelProfilesCache: ModelProfile[] | null = null
let modelProfilesRequest: Promise<ModelProfile[]> | null = null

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
  readonly code: string | undefined

  constructor(message: string, public status: number, public detail?: unknown) {
    super(message)
    this.code = detail && typeof detail === 'object' && 'code' in detail
      ? String(detail.code)
      : undefined
  }
}

export function getModelProfiles(refresh = false): Promise<ModelProfile[]> {
  if (refresh) modelProfilesCache = null
  if (modelProfilesCache) return Promise.resolve(modelProfilesCache)
  if (!modelProfilesRequest) {
    modelProfilesRequest = api<ModelProfile[]>('/model-profiles')
      .then((profiles) => {
        modelProfilesCache = profiles
        return profiles
      })
      .finally(() => { modelProfilesRequest = null })
  }
  return modelProfilesRequest
}

export function createRun(
  conversationId: string,
  input: RunCreateInput,
  attachments: Array<{ ordinal: number; file: File }> = [],
): Promise<RunAccepted> {
  const body = new FormData()
  body.append('payload', JSON.stringify(input))
  attachments.forEach((attachment) => body.append('files', attachment.file))
  return api(`/conversations/${conversationId}/runs`, {
    method: 'POST',
    body,
  })
}

function followUpForm(
  input: FollowUpWriteInput,
  attachments: File[],
): FormData {
  const body = new FormData()
  body.append('payload', JSON.stringify(input))
  attachments.forEach((attachment) => body.append('files', attachment))
  return body
}

export function getFollowUps(conversationId: string): Promise<FollowUp[]> {
  return api(`/conversations/${conversationId}/follow-ups`)
}

export function enqueueFollowUp(
  conversationId: string,
  input: FollowUpWriteInput,
  attachments: File[],
): Promise<FollowUp> {
  return api(`/conversations/${conversationId}/follow-ups`, {
    method: 'POST',
    body: followUpForm(input, attachments),
  })
}

export function beginFollowUpEdit(conversationId: string, followUpId: string): Promise<FollowUp> {
  return api(`/conversations/${conversationId}/follow-ups/${followUpId}/edit`, {
    method: 'POST',
  })
}

export function updateFollowUp(
  conversationId: string,
  followUpId: string,
  input: FollowUpWriteInput,
  attachments: File[],
): Promise<FollowUp> {
  return api(`/conversations/${conversationId}/follow-ups/${followUpId}`, {
    method: 'PUT',
    body: followUpForm(input, attachments),
  })
}

export function cancelFollowUpEdit(conversationId: string, followUpId: string): Promise<FollowUp> {
  return api(`/conversations/${conversationId}/follow-ups/${followUpId}/cancel-edit`, {
    method: 'POST',
  })
}

export function deleteFollowUp(conversationId: string, followUpId: string): Promise<void> {
  return api(`/conversations/${conversationId}/follow-ups/${followUpId}`, {
    method: 'DELETE',
  })
}

export function steerRun(runId: string, followUpId: string, generationId: string): Promise<FollowUp> {
  return api(`/runs/${runId}/steer`, {
    method: 'POST',
    body: JSON.stringify({ followup_id: followUpId, generation_id: generationId }),
  })
}

export function getRun(runId: string): Promise<ConversationRun> {
  return api(`/runs/${runId}`)
}

export function getRunEvents(runId: string, afterId = 0): Promise<RunEvent[]> {
  return api(`/runs/${runId}/events?after_id=${afterId}`)
}

export function getConversationTasks(conversationId: string): Promise<RuntimeTask[]> {
  return api(`/conversations/${conversationId}/tasks`)
}

export function stopConversationTask(conversationId: string, taskId: string): Promise<RuntimeTask> {
  return api(`/conversations/${conversationId}/tasks/${taskId}/stop`, { method: 'POST' })
}

export function getConversationTaskOutput(
  conversationId: string,
  taskId: string,
  before?: number,
): Promise<RuntimeTaskOutput> {
  const query = before === undefined ? '' : `?before=${before}`
  return api(`/conversations/${conversationId}/tasks/${taskId}/output${query}`)
}

export async function getToolOutput(executionId: string): Promise<string> {
  const response = await fetch(`/api/tool-executions/${executionId}/output`, {
    credentials: 'same-origin',
    headers: { Accept: 'text/plain' },
  })
  if (!response.ok) throw new ApiError('无法读取 Shell 完整输出', response.status)
  return response.text()
}

export function previewProjectContext(projectId: string, input: {
  profile_id: string
  conversation_id?: string
  references: RunReference[]
}): Promise<ContextBudget> {
  return api(`/projects/${projectId}/context-preview`, {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

export function browseProject(projectId: string, path = '.'): Promise<ProjectDirectoryListing> {
  return api(`/projects/${projectId}/directories?path=${encodeURIComponent(path)}`)
}

export function getWorkspaceRoots(): Promise<{ roots: string[] }> {
  return api('/workspaces/roots')
}

export function browseWorkspace(path: string): Promise<WorkspaceBrowse> {
  return api(`/workspaces/browse?path=${encodeURIComponent(path)}`)
}

export async function streamRun(
  runId: string,
  afterId: number,
  onEvent: (event: RunEvent) => void,
  signal: AbortSignal,
): Promise<number> {
  const response = await fetch(`/api/runs/${runId}/stream?after_id=${afterId}`, {
    credentials: 'same-origin',
    headers: { Accept: 'text/event-stream' },
    signal,
  })
  if (!response.ok || !response.body) throw new Error('无法建立运行事件流')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let lastId = afterId
  const consume = (block: string) => {
    const raw = block.split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (!raw) return
    const event = JSON.parse(raw) as RunEvent
    lastId = Math.max(lastId, event.id)
    onEvent(event)
  }
  while (true) {
    const { done, value } = await reader.read()
    buffer += decoder.decode(value, { stream: !done })
    const blocks = buffer.split(/\r?\n\r?\n/)
    buffer = blocks.pop() || ''
    blocks.forEach(consume)
    if (done) {
      if (buffer.trim()) consume(buffer)
      return lastId
    }
  }
}
