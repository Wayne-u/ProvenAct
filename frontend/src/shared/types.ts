export interface KnowledgeBase {
  id: string
  name: string
  description: string
  embedding_profile_id: string | null
  evidence_threshold: number
  retrieval_available: boolean
  retrieval_unavailable_reason: string | null
  rag_state: string
  created_at: string
  updated_at: string
}

export interface Health {
  status: string
  database: boolean
  ollama: boolean
  ollama_enabled: boolean
  chat_model: string
  embedding_model: string
  rag_state: string
  rag_error: string
  embedding_ready: boolean
  reranker_ready: boolean
  rag_enabled: boolean
  rag_auto_start: boolean
}

export interface RagRuntime {
  enabled: boolean
  auto_start: boolean
  state: string
  error: string
  embedding_ready: boolean
  reranker_ready: boolean
}

export interface Document {
  id: string
  knowledge_base_id: string
  name: string
  source_type: string
  source_uri: string | null
  mime_type: string | null
  status: 'queued' | 'running' | 'canceling' | 'canceled' | 'succeeded' | 'failed'
  error: string | null
  chunk_count: number
  primary_folder_id: string | null
  tag_ids: string[]
  source_relative_path: string | null
  version_count: number
  deleted_at: string | null
  created_at: string
  updated_at: string
}

export interface DocumentList { items: Document[]; total: number; offset: number; limit: number }

export interface DocumentTag {
  id: string
  knowledge_base_id: string
  name: string
  color: string
  document_count: number
}

export interface DocumentVersion {
  id: string
  document_id: string
  version_number: number
  is_active: boolean
  sha256: string
  size_bytes: number
  mime_type: string | null
  status: string
  error_message: string | null
  chunk_count: number
  created_at: string
}

export interface DirectoryImportPreview {
  id: string
  source_id: string | null
  root_name: string
  summary: Record<string, number>
  entries: Array<{
    relative_path: string
    previous_path: string | null
    change_type: string
    size_bytes: number
  }>
  expires_at: string
}

export interface DocumentFolder {
  id: string
  knowledge_base_id: string
  parent_id: string | null
  name: string
  source_kind: 'manual' | 'zotero'
  external_key: string | null
  is_system: boolean
  direct_document_count: number
  total_document_count: number
}

export interface ZoteroCollection { key: string; name: string; parent_key: string | null; item_count: number }

export interface Job {
  id: string
  knowledge_base_id: string
  document_id: string | null
  job_type: string
  status: string
  progress: number
  error: string | null
  created_at: string
}

export interface ZoteroSyncResult {
  total: number
  imported: number
  updated: number
  unchanged: number
  reclassified: number
  skipped: number
  job_ids: string[]
}

interface Citation extends EvidenceReference {
  index: number
  score?: number
  parent_id?: string | null
  support_text?: string
}

export interface EvidenceReference {
  source_type?: 'document' | 'code' | 'web'
  evidence_id?: string
  chunk_id?: string
  document_id?: string
  document_name?: string
  knowledge_base_id?: string
  knowledge_base_name?: string
  source_deleted?: boolean
  section?: string | null
  page?: number | null
  locator?: string | null
  excerpt?: string
  workspace_id?: string
  path?: string
  start_line?: number
  end_line?: number
  content_hash?: string
  url?: string
  title?: string
  domain?: string
  published_at?: string | null
  retrieved_at?: string
}

export interface Message {
  id?: string
  role: 'user' | 'assistant'
  content: string
  citations: Citation[]
  model_label?: string
  status?: 'queued' | 'running' | 'canceling' | 'canceled' | 'succeeded' | 'failed'
  error?: string | null
  references: MessageReference[]
  attachments: MessageAttachment[]
  run_id?: string | null
  run_status?: RunStatus | null
  created_at?: string
}

export interface Conversation {
  id: string
  project_id: string
  title: string
  chat_profile_id: string | null
  thinking_enabled: boolean
  thinking_effort: 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permission_mode: PermissionMode
  agent_mode: AgentMode
  active_run_status?: RunStatus | null
  archived_at: string | null
  created_at: string
  updated_at: string
}

export interface MessageAttachment {
  id: string
  ordinal: number
  display_name: string
  mime_type: string
  size_bytes: number
  is_image: boolean
}

export interface ComposerMention {
  start: number
  end: number
  label: string
  reference: RunReference
}

export type FollowUpAttachment = MessageAttachment

export interface FollowUp {
  id: string
  conversation_id: string
  branch_id: string
  mode: 'queue' | 'steer'
  status: 'pending' | 'editing' | 'consumed'
  content: string
  composer_text: string
  mentions: ComposerMention[]
  references: RunReference[]
  model_profile_id: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permission_mode: PermissionMode
  agent_mode: AgentMode
  requested_skill: string | null
  skill_arguments: string
  target_run_id: string | null
  promoted_run_id: string | null
  attachments: FollowUpAttachment[]
  created_at: string
  updated_at: string
}

export interface FollowUpWriteInput {
  content: string
  composer_text: string
  mentions: ComposerMention[]
  chat_profile_id: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permission_mode: PermissionMode
  agent_mode: AgentMode
  references: RunReference[]
  requested_skill?: string
  skill_arguments?: string
  attachment_ordinals: number[]
  retained_attachments: Array<{ id: string; ordinal: number }>
}

export type PermissionMode = 'ask' | 'auto' | 'full_access'
export type AgentMode = 'default' | 'plan'

export interface ContextBudget {
  scope: RunScope
  context_window: number
  input_limit: number
  used_tokens: number
  model_visible_tokens: number
  remaining_tokens: number
  active_run_id: string | null
  generation_id: string | null
  context_epoch: number
  compaction_trigger_tokens: number
  compaction_target_tokens: number
  compaction_trigger_ratio: number
  compaction_target_ratio: number
  system_tokens: number
  semantic_tokens: number
  dialogue_tokens: number
  historical_tool_context_tokens: number
  tool_schema_tokens: number
  skill_catalog_tokens: number
  active_skill_tokens: number
  active_tool_context_tokens: number
  tool_min_tokens: number
  output_tokens: number
  safety_tokens: number
  generation: number
  total_input_tokens: number
  total_cached_input_tokens: number
  agent_input_tokens: number
  agent_cached_input_tokens: number
}

export interface ContextCompact {
  status: 'compacted' | 'not_needed'
  before_ratio: number
  after_ratio: number
  generation: number
  trigger_tokens: number
  target_tokens: number
}

interface RetrievalHit {
  chunk_id: string
  document_id: string
  document_name: string
  text: string
  section: string | null
  page: number | null
  locator: string | null
  vector_rank: number | null
  vector_score: number | null
  fts_rank: number | null
  fts_score: number | null
  rrf_score: number
  rerank_score: number | null
  parent_id: string
  heading_path: string
  content_kind: string
  page_start: number | null
  page_end: number | null
  line_start: number | null
  line_end: number | null
}

interface SelectedEvidence extends RetrievalHit { support_text: string; token_count: number }

export interface RetrievalTrace {
  original_query: string
  standalone_question: string
  route: string
  intent: string
  subqueries: string[]
  candidates: RetrievalHit[]
  selected_evidence: SelectedEvidence[]
  model_calls: Array<Record<string, unknown>>
  timings: Record<string, number>
  elapsed_ms: number
}

export interface ModelProfile {
  id: string
  name: string
  kind: 'chat' | 'embedding'
  provider: string
  base_url: string
  model: string
  dimensions: number | null
  context_window: number | null
  max_output_tokens: number | null
  is_enabled: boolean
  is_default: boolean
  supports_vision: boolean
  has_api_key: boolean
  is_local: boolean
  created_at: string
}

export interface EvaluationDataset {
  id: string
  knowledge_base_id: string
  name: string
  created_at: string
}

export interface EvaluationRun {
  id: string
  dataset_id: string
  status: string
  config_json: string
  metrics_json: string
  error: string | null
  created_at: string
}

export interface EvaluationCase {
  id: string
  question: string
  reference_answer: string
  answerable: boolean
  expected_document_ids: string[]
  expected_evidence_texts: string[]
  retrieval_folder_ids: string[]
  tags: string[]
  notes: string
  status: 'draft' | 'approved'
}

type RunStatus = 'queued' | 'running' | 'waiting_task' | 'awaiting_approval' | 'canceling' | 'canceled' | 'succeeded' | 'failed'

export interface ToolApproval {
  id: string
  call_id: string
  tool_name: string
  status: string
  decision: string
  reason: string
  risk_types: string[]
  targets: string[]
  command: string
  cwd: string
  permission_requests: Array<{
    permission: string
    reason: string
    patterns: string[]
    always_patterns: string[]
    risk_types: string[]
    targets: string[]
    details: Record<string, unknown>
  }>
  plan_hash: string
  policy_hash: string
  can_grant_conversation: boolean
}

export interface DisplayField {
  label: string
  value: string | string[]
}

export interface ToolExecution {
  id: string
  call_id: string
  tool_name: string
  display_name: string
  status: string
  summary: string
  elapsed_ms: number
  parameters: DisplayField[]
  results: DisplayField[]
  citations: EvidenceReference[]
  artifact_available?: boolean
  artifact_media_type?: string | null
  artifact_byte_count?: number | null
  error: string | null
  error_code: string
}

export interface RuntimeTask {
  id: string
  run_id: string
  call_id: string
  kind: string
  status: 'queued' | 'running' | 'canceling' | 'succeeded' | 'failed' | 'canceled' | 'interrupted'
  command: string
  cwd: string
  effect: 'read_only' | 'mutating'
  pid: number | null
  shell_version: string
  exit_code: number | null
  elapsed_ms: number | null
  timed_out: boolean
  artifact_available: boolean
  error: string
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface RuntimeTaskOutput {
  content: string
  start: number
  end: number
  total_bytes: number
  has_more_before: boolean
  status: RuntimeTask['status']
}

export interface ConversationRun {
  id: string
  conversation_id: string
  user_message_id: string
  assistant_message_id: string
  retry_of_run_id: string | null
  workspace_change_count: number
  can_revert: boolean
  reverted_at: string | null
  code_validation_stale?: boolean
  status: RunStatus
  stage: string
  generation_id: string | null
  initial_generation_id: string | null
  context_epoch: number
  context_used_tokens: number
  model_profile_id: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permission_mode: PermissionMode
  agent_mode: AgentMode
  scope: RunScope
  workspace_root: string
  max_tool_calls: number
  tool_calls_used: number
  tool_execution_count: number
  current_activity: string
  input_tokens: number
  output_tokens: number
  reasoning_tokens: number
  cached_input_tokens: number
  model_calls: number
  peak_input_tokens: number
  active_skill: ActiveSkill | null
  tool_schema_tokens: number
  tool_schema_hash: string
  tool_protocol_version: number
  skill_catalog_tokens: number
  active_skill_tokens: number
  context_tail_tokens: number
  error: string | null
  pending_approvals: ToolApproval[]
  created_at: string
  updated_at: string
  started_at: string | null
  finished_at: string | null
}

export interface RunEvent {
  id: number
  event_type: string
  status: string
  title: string
  detail: string
  fields: DisplayField[]
  citations: EvidenceReference[]
  tool: ToolExecution | null
  created_at: string
}

export interface RunAccepted {
  run: ConversationRun
  user_message_id: string
  assistant_message_id: string
  warnings: string[]
}

export interface RunCreateInput {
  content: string
  chat_profile_id?: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  permission_mode: PermissionMode
  agent_mode?: AgentMode
  references: RunReference[]
  requested_skill?: string
  skill_arguments?: string
  attachment_ordinals: number[]
}

interface ActiveSkill {
  name: string
  version: string
  source: 'project' | 'user' | 'system'
  sha256: string
  invocation: 'manual' | 'model'
}

interface WorkspaceChange {
  id: string
  path: string
  change_type: 'created' | 'modified' | 'deleted'
  content_kind: 'text' | 'metadata'
  revertable: boolean
  before_size: number | null
  after_size: number | null
}

export interface WorkspaceChanges {
  run_id: string
  changes: WorkspaceChange[]
  source_change_count: number
  metadata_change_count: number
  added_lines: number
  deleted_lines: number
  notice: string
}

export interface RollbackResult {
  mode: 'code' | 'context' | 'both'
  checkpoint_id: string
  branch_id: string
  generation: number
  workspace_reverted: boolean
  code_validation_invalidated: number
  context_workspace_consistent: boolean
}

export interface WorkspaceBrowse {
  path: string
  parent: string | null
  directories: { name: string; path: string }[]
}

interface MountedKnowledgeBase {
  id: string
  name: string
}

export interface Project {
  id: string
  name: string
  root_path: string
  archived_at: string | null
  created_at: string
  updated_at: string
  knowledge_bases: MountedKnowledgeBase[]
}

export interface ProjectDirectoryListing {
  path: string
  parent: string | null
  directories: { name: string; path: string }[]
}

export interface NetworkProviderConfig {
  provider: 'tavily' | 'brave'
  display_name: string
  enabled: boolean
  configured: boolean
  api_key_length: number
  updated_at: string | null
}

export interface NetworkProviderTestResult {
  ok: boolean
  provider: 'tavily' | 'brave'
  latency_ms: number
  result_count: number
}

export interface ProjectNetworkSettings {
  enabled: boolean
  search_enabled: boolean
  fetch_enabled: boolean
  search_provider: 'tavily' | 'brave'
  search_mode: 'balanced' | 'deep'
  safe_search: 'strict' | 'moderate' | 'off'
  blocked_domains: string[]
  sha256: string
  provider_configured: boolean
  provider_enabled: boolean
  search_available: boolean
  fetch_available: boolean
  updated_at: string | null
}

export interface SkillSummary {
  name: string
  description: string
  version: string
  argument_hint: string
  when_to_use: string
  allowed_tools: string[]
  paths: string[]
  user_invocable: boolean
  model_invocable: boolean
  source: 'project' | 'user' | 'system'
  relative_path: string
  sha256: string
  enabled: boolean
  valid: boolean
  removable: boolean
  errors: string[]
  shadowed_source: 'project' | 'user' | 'system' | null
}

export interface SkillDetail extends SkillSummary {
  content: string
}

export type RunReference =
  | { kind: 'workspace_path'; path: string }
  | { kind: 'knowledge_base'; knowledge_base_id: string }
  | { kind: 'knowledge_folder'; knowledge_base_id: string; folder_id: string }

export type MessageReference =
  | { kind: 'workspace_path'; path: string }
  | {
    kind: 'knowledge_base'
    knowledge_base_id: string
    knowledge_base_name: string
    source_deleted?: boolean
  }
  | {
    kind: 'knowledge_folder'
    knowledge_base_id: string
    knowledge_base_name: string
    folder_id: string
    folder_path: string
    source_deleted?: boolean
    folder_deleted?: boolean
  }

interface RunKnowledgeScope {
  knowledge_base_id: string
  knowledge_base_name: string
  folders: Array<{ folder_id: string; display_path: string }>
}

interface RunScope {
  version: number
  workspace_paths: string[]
  knowledge_bases: RunKnowledgeScope[]
  knowledge_explicit: boolean
  warnings: string[]
}
