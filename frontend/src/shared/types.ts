export interface KnowledgeBase {
  id: string
  name: string
  description: string
  embedding_profile_id: string
  planner_profile_id: string | null
  local_fallback_profile_id: string | null
  evidence_threshold: number
  created_at: string
  updated_at: string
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

export interface Citation {
  index: number
  chunk_id: string
  document_id: string
  document_name: string
  section: string | null
  page: number | null
  locator: string | null
  excerpt: string
  score: number
  parent_id?: string | null
  support_text?: string
}

export interface Message {
  id?: string
  role: 'user' | 'assistant'
  content: string
  citations: Citation[]
  model_label?: string
  status?: 'queued' | 'running' | 'succeeded' | 'failed'
  error?: string | null
  retrieval_folder_ids?: string[]
  scope_source?: 'default' | 'mention' | 'inherited' | 'reset'
  failure_stage?: string | null
  locally_retryable?: boolean
  created_at?: string
}

export interface Conversation {
  id: string
  knowledge_base_id: string
  title: string
  chat_profile_id: string | null
  thinking_enabled: boolean
  thinking_effort: 'low' | 'medium' | 'high' | 'xhigh'
  active_retrieval_folder_ids: string[]
  created_at: string
  updated_at: string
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

export interface AgentTask {
  id: string
  knowledge_base_id: string
  conversation_id: string | null
  model_profile_id: string
  title: string
  objective: string
  status: 'queued' | 'running' | 'paused' | 'canceling' | 'canceled' | 'succeeded' | 'failed'
  stage: 'planning' | 'researching' | 'global_review' | 'supplementing' | 'writing' | 'done'
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh'
  max_parallel_agents: number
  active_agent_count: number
  max_tool_calls: number
  max_minutes: number
  tool_calls_used: number
  review_round: number
  input_tokens: number
  output_tokens: number
  current_step: string
  plan: string[]
  plan_steps: AgentPlanStep[]
  report_markdown: string
  citations: Array<{ document_id: string; document_name: string; page?: number; section?: string }>
  error: string | null
  retrieval_folder_ids: string[]
  created_at: string
  updated_at: string
}

interface AgentPlanStep {
  id: string
  key: string
  title: string
  depends_on: string[]
  acceptance_criteria: string
  status: 'pending' | 'researching' | 'reviewing' | 'retrying' | 'completed' | 'insufficient' | 'failed'
  supplemental: boolean
  review_round: number
  evidence_count: number
  current_activity: string
  review_summary: string | null
  missing_evidence: string[]
  error: string | null
}

export interface AgentEvent {
  id: string
  sequence: number
  event_type: string
  summary: string
  payload: Record<string, unknown>
  created_at: string
}
