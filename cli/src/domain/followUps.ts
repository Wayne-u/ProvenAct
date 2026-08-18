import {openAsBlob} from 'node:fs'
import {stat} from 'node:fs/promises'
import {basename} from 'node:path'
import {z} from 'zod'

import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {ApiClient} from '../core/api.js'
import type {RunReference} from './chat.js'

const referenceSchema = z.discriminatedUnion('kind', [
  z.object({kind: z.literal('workspace_path'), path: z.string()}),
  z.object({kind: z.literal('knowledge_base'), knowledge_base_id: z.string()}),
  z.object({kind: z.literal('knowledge_folder'), knowledge_base_id: z.string(), folder_id: z.string()}),
])

const followUpAttachmentSchema = z.object({
  id: z.string(), ordinal: z.number().int().positive(), display_name: z.string(),
  mime_type: z.string(), size_bytes: z.number().int().nonnegative(), is_image: z.boolean(),
})

const followUpSchema = z.object({
  id: z.string(), conversation_id: z.string(), branch_id: z.string(),
  mode: z.enum(['queue', 'steer']), status: z.enum(['pending', 'editing', 'consumed']),
  content: z.string(), composer_text: z.string(), mentions: z.array(z.unknown()),
  references: z.array(referenceSchema), model_profile_id: z.string(),
  thinking_effort: z.enum(['off', 'low', 'medium', 'high', 'xhigh', 'max']),
  permission_mode: z.enum(['ask', 'auto', 'full_access']),
  agent_mode: z.enum(['default', 'plan']), requested_skill: z.string().nullable(), skill_arguments: z.string(),
  target_run_id: z.string().nullable(), promoted_run_id: z.string().nullable(),
  attachments: z.array(followUpAttachmentSchema), created_at: z.string(), updated_at: z.string(),
})

export type FollowUp = z.infer<typeof followUpSchema>
type FollowUpAttachment = z.infer<typeof followUpAttachmentSchema>

export interface FollowUpInput {
  content: string
  composerText: string
  profileId: string
  thinkingEffort: ThinkingEffort
  permissionMode: PermissionMode
  agentMode: AgentMode
  requestedSkill?: string
  references: RunReference[]
  files: string[]
  retainedAttachments: FollowUpAttachment[]
}

async function form(input: FollowUpInput): Promise<FormData> {
  const body = new FormData()
  const nextOrdinal = Math.max(0, ...input.retainedAttachments.map((item) => item.ordinal)) + 1
  body.append('payload', JSON.stringify({
    content: input.content,
    composer_text: input.composerText,
    mentions: [],
    chat_profile_id: input.profileId,
    thinking_effort: input.thinkingEffort,
    permission_mode: input.permissionMode,
    agent_mode: input.agentMode,
    ...(input.requestedSkill ? {requested_skill: input.requestedSkill, skill_arguments: input.content} : {}),
    references: input.references,
    attachment_ordinals: input.files.map((_file, index) => nextOrdinal + index),
    retained_attachments: input.retainedAttachments.map((item) => ({id: item.id, ordinal: item.ordinal})),
  }))
  for (const path of input.files) {
    const info = await stat(path)
    if (!info.isFile()) throw new Error(`附件不是文件：${path}`)
    body.append('files', await openAsBlob(path), basename(path))
  }
  return body
}

export class FollowUpClient {
  constructor(private readonly api: ApiClient) {}

  list(conversationId: string): Promise<FollowUp[]> {
    return this.api.request(`/conversations/${conversationId}/follow-ups`, z.array(followUpSchema))
  }

  async enqueue(conversationId: string, input: FollowUpInput): Promise<FollowUp> {
    return this.api.request(`/conversations/${conversationId}/follow-ups`, followUpSchema, {
      method: 'POST', body: await form(input),
    })
  }

  beginEdit(conversationId: string, followUpId: string): Promise<FollowUp> {
    return this.api.request(`/conversations/${conversationId}/follow-ups/${followUpId}/edit`, followUpSchema, {method: 'POST'})
  }

  async update(conversationId: string, followUpId: string, input: FollowUpInput): Promise<FollowUp> {
    return this.api.request(`/conversations/${conversationId}/follow-ups/${followUpId}`, followUpSchema, {
      method: 'PUT', body: await form(input),
    })
  }

  cancelEdit(conversationId: string, followUpId: string): Promise<FollowUp> {
    return this.api.request(`/conversations/${conversationId}/follow-ups/${followUpId}/cancel-edit`, followUpSchema, {method: 'POST'})
  }

  remove(conversationId: string, followUpId: string): Promise<void> {
    return this.api.request(`/conversations/${conversationId}/follow-ups/${followUpId}`, z.void(), {method: 'DELETE'})
  }

  steer(runId: string, followUpId: string, generationId: string): Promise<FollowUp> {
    return this.api.request(`/runs/${runId}/steer`, followUpSchema, {
      method: 'POST', body: JSON.stringify({followup_id: followUpId, generation_id: generationId}),
    })
  }
}
