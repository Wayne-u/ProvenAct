export interface KnowledgeBase {
  id: string
  name: string
  description: string
  embedding_profile_id: string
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
  status: 'queued' | 'running' | 'succeeded' | 'failed'
  error: string | null
  chunk_count: number
  created_at: string
  updated_at: string
}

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
}

export interface Message {
  id?: string
  role: 'user' | 'assistant'
  content: string
  citations: Citation[]
  model_label?: string
  status?: 'queued' | 'running' | 'succeeded' | 'failed'
  error?: string | null
  created_at?: string
}

export interface Conversation {
  id: string
  knowledge_base_id: string
  title: string
  chat_profile_id: string | null
  thinking_enabled: boolean
  thinking_effort: 'low' | 'medium' | 'high' | 'xhigh'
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
}

export interface RetrievalTrace {
  original_query: string
  rewritten_query: string
  hits: RetrievalHit[]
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
  is_default: boolean
  has_api_key: boolean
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
  results_json: string
  error: string | null
  created_at: string
}

export interface AgentTask {
  id: string
  knowledge_base_id: string
  conversation_id: string | null
  model_profile_id: string
  title: string
  objective: string
  status: 'queued' | 'running' | 'paused' | 'canceling' | 'canceled' | 'succeeded' | 'failed'
  thinking_effort: 'off' | 'low' | 'medium' | 'high' | 'xhigh'
  max_tool_calls: number
  max_steps: number
  max_minutes: number
  tool_calls_used: number
  step_count: number
  current_step: string
  plan: string[]
  report_markdown: string
  citations: Array<{ document_id: string; document_name: string; page?: number; section?: string }>
  error: string | null
  created_at: string
  updated_at: string
}

export interface AgentEvent {
  id: string
  sequence: number
  event_type: string
  summary: string
  payload: Record<string, unknown>
  created_at: string
}
