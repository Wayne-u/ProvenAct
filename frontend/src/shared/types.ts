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
  source_type?: 'document' | 'code'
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
  report_summary?: string
  run_id?: string | null
  run_mode?: RunMode | null
  run_status?: RunStatus | null
  created_at?: string
}

export interface Conversation {
  id: string
  project_id: string
  title: string
  chat_profile_id: string | null
  thinking_enabled: boolean
  thinking_effort: 'low' | 'medium' | 'high' | 'xhigh'
  created_at: string
  updated_at: string
}

export interface ContextBudget {
  mode: RunMode
  scope: RunScope
  context_window: number
  input_limit: number
  available_tokens: number
  system_tokens: number
  memory_tokens: number
  history_tokens: number
  tool_schema_tokens: number
  tool_current_tokens: number
  tool_min_tokens: number
  tool_soft_tokens: number
  tool_hard_tokens: number
  output_tokens: number
  safety_tokens: number
}

export interface MemoryItem {
  text: string
  source_message_id: string
  source_role: 'user' | 'assistant'
  source_created_at: string
}

export interface ConversationMemory {
  version: 2
  token_count: number
  token_limit: number
  boundary_message_id: string | null
  goals: MemoryItem[]
  preferences: MemoryItem[]
  constraints: MemoryItem[]
  decisions: MemoryItem[]
  facts: MemoryItem[]
  entities: MemoryItem[]
  open_items: MemoryItem[]
  outcomes: MemoryItem[]
}

export interface MemoryCompactResult {
  status: 'compacted' | 'refreshed' | 'not_needed'
  boundary_message_id: string | null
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

export type RunMode = 'chat' | 'deep_research'
type RunStatus = 'queued' | 'running' | 'awaiting_approval' | 'canceling' | 'canceled' | 'succeeded' | 'failed'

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
  error: string | null
}

export interface ResearchStep {
  id: string
  key: string
  title: string
  position: number
  depends_on: string[]
  acceptance_criteria: string
  status: string
  supplemental: boolean
  evidence_count: number
  current_activity: string
  result_summary: string
  termination_reason?: string
  review_summary: string
  missing_evidence: string[]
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
  mode: RunMode
  status: RunStatus
  stage: string
  model_profile_id: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh'
  scope: RunScope
  workspace_root: string
  max_parallel_agents: number
  max_tool_calls: number
  tool_calls_used: number
  current_activity: string
  report_summary: string
  has_evidence_gaps: boolean
  input_tokens: number
  output_tokens: number
  reasoning_tokens: number
  cached_input_tokens: number
  model_calls: number
  peak_input_tokens: number
  error: string | null
  active_agent_count: number
  pending_approvals: ToolApproval[]
  steps: ResearchStep[]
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
  step_id: string | null
  fields: DisplayField[]
  citations: EvidenceReference[]
  tool: ToolExecution | null
  created_at: string
}

export interface RunAccepted {
  run: ConversationRun
  user_message_id: string
  assistant_message_id: string
}

export interface RunCreateInput {
  mode: RunMode
  content: string
  chat_profile_id?: string
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh'
  references: RunReference[]
  max_parallel_agents: number
  max_tool_calls: number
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

export interface ProjectShellPolicy {
  path: string
  source: 'default' | 'file'
  status: 'valid' | 'invalid'
  raw: string
  file_sha256: string
  policy_hash: string
  policy: Record<string, unknown> | null
  errors: string[]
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
