import {z} from 'zod'

export const healthSchema = z.object({
  app_version: z.string().min(1),
  api_protocol_version: z.number().int().positive(),
  status: z.string(),
  database: z.boolean(),
  chat_model: z.string(),
  rag_state: z.string(),
  rag_error: z.string(),
})

export const authUserSchema = z.object({
  username: z.string(),
  is_admin: z.boolean(),
  must_change_password: z.boolean(),
})

export const sessionCookiesSchema = z.object({
  rag_session: z.string().min(1),
  rag_csrf: z.string().min(1),
})

export const projectSchema = z.object({
  id: z.string(),
  name: z.string(),
  root_path: z.string(),
  archived_at: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
  knowledge_bases: z.array(z.object({id: z.string(), name: z.string()})),
})

export const conversationSchema = z.object({
  id: z.string(),
  project_id: z.string(),
  title: z.string(),
  chat_profile_id: z.string().nullable(),
  thinking_enabled: z.boolean(),
  thinking_effort: z.enum(['off', 'low', 'medium', 'high', 'xhigh', 'max']),
  permission_mode: z.enum(['ask', 'auto', 'full_access']),
  agent_mode: z.enum(['default', 'plan']),
  active_run_status: z.string().nullable(),
  archived_at: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
})

export const modelProfileSchema = z.object({
  id: z.string(),
  name: z.string(),
  kind: z.string(),
  provider: z.string(),
  base_url: z.string(),
  model: z.string(),
  dimensions: z.number().int().nullable(),
  context_window: z.number().int().nullable(),
  max_output_tokens: z.number().int().nullable(),
  is_enabled: z.boolean(),
  is_default: z.boolean(),
  supports_vision: z.boolean(),
  has_api_key: z.boolean(),
  is_local: z.boolean(),
  created_at: z.string(),
})

export const knowledgeBaseSchema = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  embedding_profile_id: z.string().nullable(),
  evidence_threshold: z.number(),
  retrieval_available: z.boolean(),
  retrieval_unavailable_reason: z.string().nullable(),
  rag_state: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
})

export const skillSummarySchema = z.object({
  name: z.string(),
  description: z.string(),
  version: z.string(),
  argument_hint: z.string(),
  when_to_use: z.string(),
  allowed_tools: z.array(z.string()),
  paths: z.array(z.string()),
  user_invocable: z.boolean(),
  model_invocable: z.boolean(),
  source: z.enum(['project', 'user', 'system']),
  relative_path: z.string(),
  sha256: z.string(),
  enabled: z.boolean(),
  valid: z.boolean(),
  removable: z.boolean(),
  errors: z.array(z.string()),
  shadowed_source: z.enum(['project', 'user', 'system']).nullable(),
})

export type Health = z.infer<typeof healthSchema>
export type AuthUser = z.infer<typeof authUserSchema>
export type SessionCookies = z.infer<typeof sessionCookiesSchema>
export type Project = z.infer<typeof projectSchema>
export type Conversation = z.infer<typeof conversationSchema>
export type ModelProfile = z.infer<typeof modelProfileSchema>
export type KnowledgeBase = z.infer<typeof knowledgeBaseSchema>
export type SkillSummary = z.infer<typeof skillSummarySchema>
