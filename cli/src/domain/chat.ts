import {openAsBlob} from 'node:fs'
import {stat} from 'node:fs/promises'
import {basename} from 'node:path'
import {z} from 'zod'

import {ApiContractError, type ApiClient} from '../core/api.js'
import {conversationSchema, skillSummarySchema, type Conversation, type SkillSummary} from '../core/schemas.js'

const recordSchema = z.record(z.string(), z.unknown())

const attachmentSchema = z.object({
  id: z.string(),
  ordinal: z.number().int(),
  display_name: z.string(),
  mime_type: z.string(),
  size_bytes: z.number().int(),
  is_image: z.boolean(),
})

const messageSchema = z.object({
  id: z.string(),
  role: z.enum(['user', 'assistant']),
  content: z.string(),
  citations: z.array(recordSchema),
  model_label: z.string(),
  status: z.string(),
  error: z.string().nullable(),
  references: z.array(recordSchema),
  attachments: z.array(attachmentSchema),
  run_id: z.string().nullable(),
  run_status: z.string().nullable(),
  run_kind: z.enum(['agent', 'manual_shell']).nullable(),
  created_at: z.string(),
})

const approvalSchema = z.object({
  id: z.string(),
  call_id: z.string(),
  tool_name: z.string(),
  status: z.string(),
  decision: z.string(),
  reason: z.string(),
  risk_types: z.array(z.string()),
  targets: z.array(z.string()),
  command: z.string(),
  cwd: z.string(),
  permission_requests: z.array(recordSchema),
  plan_hash: z.string(),
  policy_hash: z.string(),
  can_grant_conversation: z.boolean(),
})

const displayFieldSchema = z.object({
  label: z.string(),
  value: z.union([z.string(), z.array(z.string())]),
})

const toolExecutionSchema = z.object({
  id: z.string(),
  call_id: z.string(),
  tool_name: z.string(),
  display_name: z.string(),
  status: z.string(),
  summary: z.string(),
  elapsed_ms: z.number().int(),
  parameters: z.array(displayFieldSchema),
  results: z.array(displayFieldSchema),
  citations: z.array(recordSchema),
  artifact_available: z.boolean(),
  artifact_media_type: z.string().nullable(),
  artifact_byte_count: z.number().int().nullable(),
  error: z.string().nullable(),
  error_code: z.string(),
})

const runSchema = z.object({
  id: z.string(),
  run_kind: z.enum(['agent', 'manual_shell']),
  conversation_id: z.string(),
  user_message_id: z.string(),
  assistant_message_id: z.string(),
  status: z.string(),
  stage: z.string(),
  generation_id: z.string().nullable(),
  context_epoch: z.number().int().nonnegative(),
  context_used_tokens: z.number().int().nonnegative(),
  current_activity: z.string(),
  model_profile_id: z.string(),
  thinking_effort: z.string(),
  permission_mode: z.enum(['ask', 'auto', 'full_access']),
  agent_mode: z.enum(['default', 'plan']),
  pending_approvals: z.array(approvalSchema),
  error: z.string().nullable(),
})

const runEventSchema = z.object({
  id: z.number().int(),
  event_type: z.string(),
  status: z.string(),
  title: z.string(),
  detail: z.string(),
  fields: z.array(displayFieldSchema),
  citations: z.array(recordSchema),
  tool: toolExecutionSchema.nullable(),
  created_at: z.string(),
})

const acceptedSchema = z.object({
  run: runSchema,
  user_message_id: z.string(),
  assistant_message_id: z.string(),
  warnings: z.array(z.string()),
})

const rollbackSchema = z.object({
  mode: z.enum(['code', 'context', 'both']),
  checkpoint_id: z.string(),
  branch_id: z.string(),
  generation: z.number().int(),
  workspace_reverted: z.boolean(),
  code_validation_invalidated: z.number().int(),
  context_workspace_consistent: z.boolean(),
})

const forkSchema = z.object({
  conversation: conversationSchema,
  workspace_consistent: z.boolean(),
})

const checkpointSchema = z.object({
  run_id: z.string(),
  run_kind: z.enum(['agent', 'manual_shell']),
  status: z.enum(['succeeded', 'failed', 'canceled']),
  prompt: z.string(),
  generation: z.number().int().positive(),
  workspace_change_count: z.number().int().nonnegative(),
  added_lines: z.number().int().nonnegative(),
  deleted_lines: z.number().int().nonnegative(),
  changed_paths: z.array(z.string()),
  is_current: z.boolean(),
  created_at: z.string(),
})

const contextBudgetSchema = z.object({
  context_window: z.number().int().positive(),
  input_limit: z.number().int().positive(),
  used_tokens: z.number().int().nonnegative(),
  model_visible_tokens: z.number().int().nonnegative(),
  remaining_tokens: z.number().int(),
  active_run_id: z.string().nullable(),
  generation_id: z.string().nullable(),
  context_epoch: z.number().int().nonnegative(),
  compaction_trigger_tokens: z.number().int().nonnegative(),
  compaction_target_tokens: z.number().int().nonnegative(),
  compaction_trigger_ratio: z.number().nonnegative(),
  compaction_target_ratio: z.number().nonnegative(),
  system_tokens: z.number().int().nonnegative(),
  semantic_tokens: z.number().int().nonnegative(),
  dialogue_tokens: z.number().int().nonnegative(),
  historical_tool_context_tokens: z.number().int().nonnegative(),
  tool_schema_tokens: z.number().int().nonnegative(),
  skill_catalog_tokens: z.number().int().nonnegative(),
  active_skill_tokens: z.number().int().nonnegative(),
  active_tool_context_tokens: z.number().int().nonnegative(),
})

const compactSchema = z.object({
  status: z.enum(['compacted', 'not_needed']),
  before_ratio: z.number().nonnegative(),
  after_ratio: z.number().nonnegative(),
  generation: z.number().int().nonnegative(),
})

const runtimeTaskSchema = z.object({
  id: z.string(),
  run_id: z.string(),
  call_id: z.string(),
  kind: z.string(),
  status: z.enum(['queued', 'running', 'canceling', 'succeeded', 'failed', 'canceled', 'interrupted']),
  command: z.string(),
  cwd: z.string(),
  effect: z.enum(['read_only', 'mutating']),
  pid: z.number().int().nullable(),
  shell_version: z.string(),
  exit_code: z.number().int().nullable(),
  elapsed_ms: z.number().int().nullable(),
  timed_out: z.boolean(),
  artifact_available: z.boolean(),
  error: z.string(),
  notification_run_id: z.string().nullable(),
  notification_consumed_at: z.string().nullable(),
  created_at: z.string(),
  started_at: z.string().nullable(),
  finished_at: z.string().nullable(),
})

const runtimeTaskOutputSchema = z.object({
  content: z.string(),
  start: z.number().int(),
  end: z.number().int(),
  total_bytes: z.number().int(),
  has_more_before: z.boolean(),
  status: runtimeTaskSchema.shape.status,
})

export type RunReference =
  | {kind: 'workspace_path'; path: string}
  | {kind: 'knowledge_base'; knowledge_base_id: string}
  | {kind: 'knowledge_folder'; knowledge_base_id: string; folder_id: string}
export type Message = z.infer<typeof messageSchema>
export type ConversationRun = z.infer<typeof runSchema>
export type RunEvent = z.infer<typeof runEventSchema>
export type ToolExecution = z.infer<typeof toolExecutionSchema>
export type ToolApproval = z.infer<typeof approvalSchema>
export type ApprovalDecision = 'once' | 'conversation' | 'reject'
export type ContextBudget = z.infer<typeof contextBudgetSchema>
export type RevertCheckpoint = z.infer<typeof checkpointSchema>
export type RuntimeTask = z.infer<typeof runtimeTaskSchema>
export type RuntimeTaskOutput = z.infer<typeof runtimeTaskOutputSchema>

export interface RunInput {
  content: string
  profileId: string
  thinkingEffort: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permissionMode: 'ask' | 'auto' | 'full_access'
  agentMode: 'default' | 'plan'
  references: RunReference[]
  files: string[]
  requestedSkill?: string
}

export const terminalRunStatuses = new Set(['succeeded', 'failed', 'canceled'])

export class ChatClient {
  constructor(private readonly api: ApiClient) {}

  messages(conversationId: string): Promise<Message[]> {
    return this.api.request(`/conversations/${conversationId}/messages`, z.array(messageSchema))
  }

  createConversation(projectId: string, title: string, profileId: string, settings: Pick<
    RunInput,
    'thinkingEffort' | 'permissionMode' | 'agentMode'
  >): Promise<Conversation> {
    return this.api.request(`/projects/${projectId}/conversations`, conversationSchema, {
      method: 'POST',
      body: JSON.stringify({
        title,
        chat_profile_id: profileId,
        thinking_enabled: settings.thinkingEffort !== 'off',
        thinking_effort: settings.thinkingEffort === 'off' ? 'medium' : settings.thinkingEffort,
        permission_mode: settings.permissionMode,
        agent_mode: settings.agentMode,
      }),
    })
  }

  run(runId: string): Promise<ConversationRun> {
    return this.api.request(`/runs/${runId}`, runSchema)
  }

  events(runId: string): Promise<RunEvent[]> {
    return this.api.request(`/runs/${runId}/events`, z.array(runEventSchema))
  }

  cancel(runId: string): Promise<ConversationRun> {
    return this.api.request(`/runs/${runId}/cancel`, runSchema, {method: 'POST'})
  }

  restart(runId: string): Promise<ConversationRun> {
    return this.api.request(`/runs/${runId}/restart`, runSchema, {method: 'POST'})
  }

  rollback(runId: string, mode: 'code' | 'context' | 'both') {
    return this.api.request(`/runs/${runId}/rollback`, rollbackSchema, {
      method: 'POST',
      body: JSON.stringify({mode}),
    })
  }

  fork(runId: string) {
    return this.api.request(`/runs/${runId}/fork`, forkSchema, {method: 'POST'})
  }

  checkpoints(conversationId: string): Promise<RevertCheckpoint[]> {
    return this.api.request(`/conversations/${conversationId}/checkpoints`, z.array(checkpointSchema))
  }

  tasks(conversationId: string): Promise<RuntimeTask[]> {
    return this.api.request(`/conversations/${conversationId}/tasks`, z.array(runtimeTaskSchema))
  }

  taskOutput(conversationId: string, taskId: string, before?: number): Promise<RuntimeTaskOutput> {
    const query = before === undefined ? '' : `?before=${before}`
    return this.api.request(`/conversations/${conversationId}/tasks/${taskId}/output${query}`, runtimeTaskOutputSchema)
  }

  stopTask(conversationId: string, taskId: string): Promise<RuntimeTask> {
    return this.api.request(`/conversations/${conversationId}/tasks/${taskId}/stop`, runtimeTaskSchema, {method: 'POST'})
  }

  async toolOutput(executionId: string): Promise<string> {
    const response = await this.api.fetch(`/tool-executions/${executionId}/output`, {
      headers: {Accept: 'text/plain'},
    })
    return response.text()
  }

  skills(projectId: string): Promise<SkillSummary[]> {
    return this.api.request(`/projects/${projectId}/skills`, z.array(skillSummarySchema))
  }

  contextBudget(projectId: string, profileId: string, conversationId?: string) {
    return this.api.request(`/projects/${projectId}/context-preview`, contextBudgetSchema, {
      method: 'POST',
      body: JSON.stringify({profile_id: profileId, conversation_id: conversationId ?? null, references: []}),
    })
  }

  clearConversation(conversationId: string): Promise<void> {
    return this.api.request(`/conversations/${conversationId}/messages`, z.void(), {method: 'DELETE'})
  }

  compactConversation(conversationId: string) {
    return this.api.request(`/conversations/${conversationId}/compact`, compactSchema, {method: 'POST'})
  }

  decideApproval(runId: string, approvalId: string, decision: ApprovalDecision): Promise<ConversationRun> {
    return this.api.request(`/runs/${runId}/approvals/${approvalId}`, runSchema, {
      method: 'POST',
      body: JSON.stringify({decision}),
    })
  }

  async createRun(conversationId: string, input: RunInput) {
    const body = new FormData()
    body.append('payload', JSON.stringify({
      content: input.content,
      chat_profile_id: input.profileId,
      thinking_effort: input.thinkingEffort,
      permission_mode: input.permissionMode,
      agent_mode: input.agentMode,
      references: input.references,
      ...(input.requestedSkill ? {
        requested_skill: input.requestedSkill,
        skill_arguments: input.content,
      } : {}),
      attachment_ordinals: input.files.map((_file, index) => index + 1),
    }))
    for (const path of input.files) {
      const info = await stat(path)
      if (!info.isFile()) throw new Error(`附件不是文件：${path}`)
      body.append('files', await openAsBlob(path), basename(path))
    }
    return this.api.request(`/conversations/${conversationId}/runs`, acceptedSchema, {
      method: 'POST',
      body,
    })
  }

  createShell(conversationId: string, command: string) {
    return this.api.request(`/conversations/${conversationId}/shell`, acceptedSchema, {
      method: 'POST',
      body: JSON.stringify({command}),
    })
  }

  async stream(runId: string, afterId: number, onEvent: (event: RunEvent) => void, signal: AbortSignal) {
    const response = await this.api.fetch(`/runs/${runId}/stream?after_id=${afterId}`, {
      headers: {Accept: 'text/event-stream'},
      signal,
    })
    if (!response.body) throw new ApiContractError('运行事件流没有响应体')
    try {
      return await consumeSse(response.body, afterId, onEvent)
    } catch (error) {
      if ((error as Error).name === 'AbortError') throw error
      if (error instanceof SyntaxError || error instanceof z.ZodError) {
        throw new ApiContractError('运行事件流与 CLI 契约不兼容', {cause: error})
      }
      throw error
    }
  }
}

export async function consumeSse(
  stream: ReadableStream<Uint8Array>,
  afterId: number,
  onEvent: (event: RunEvent) => void,
): Promise<number> {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let cursor = afterId
  const consume = (block: string) => {
    const data = block.split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (!data) return
    const event = runEventSchema.parse(JSON.parse(data))
    if (event.id <= cursor) return
    cursor = event.id
    onEvent(event)
  }
  while (true) {
    const {done, value} = await reader.read()
    buffer += decoder.decode(value, {stream: !done})
    const blocks = buffer.split(/\r?\n\r?\n/)
    buffer = blocks.pop() ?? ''
    blocks.forEach(consume)
    if (done) {
      if (buffer.trim()) consume(buffer)
      return cursor
    }
  }
}

export function parseReference(value: string): RunReference {
  if (!value) throw new Error('引用不能为空')
  if (value.startsWith('kb:')) {
    const knowledgeBaseId = value.slice(3)
    if (!knowledgeBaseId) throw new Error('知识库引用格式：kb:<knowledge-base-id>')
    return {kind: 'knowledge_base', knowledge_base_id: knowledgeBaseId}
  }
  if (value.startsWith('folder:')) {
    const [knowledgeBaseId, folderId, extra] = value.slice(7).split(':')
    if (!knowledgeBaseId || !folderId || extra) {
      throw new Error('知识库文件夹引用格式：folder:<knowledge-base-id>:<folder-id>')
    }
    return {kind: 'knowledge_folder', knowledge_base_id: knowledgeBaseId, folder_id: folderId}
  }
  return {kind: 'workspace_path', path: value}
}
