import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ChatPanel } from '../features/chat/ChatPanel'
import type { Conversation, KnowledgeBase, ModelProfile } from '../shared/types'

vi.mock('../shared/api', () => ({
  api: vi.fn(() => Promise.resolve([])),
  previewProjectContext: vi.fn(() => Promise.resolve({
    mode: 'chat', context_window: 128000, input_limit: 108000, available_tokens: 100000,
    scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
    system_tokens: 1000, memory_tokens: 0, history_tokens: 0, tool_schema_tokens: 0,
    tool_current_tokens: 0, tool_min_tokens: 0, tool_soft_tokens: 0, tool_hard_tokens: 0,
    output_tokens: 16000, safety_tokens: 4000,
  })),
  browseProject: vi.fn(),
  createRun: vi.fn(),
  getRun: vi.fn(),
  getRunEvents: vi.fn().mockResolvedValue([]),
  streamRun: vi.fn(),
}))

const kb: KnowledgeBase = {
  id: 'kb-1', name: '项目资料', description: '', embedding_profile_id: null,
  evidence_threshold: 0.5, retrieval_available: false,
  retrieval_unavailable_reason: 'embedding_not_configured', rag_state: 'unavailable',
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}
const conversation: Conversation = {
  id: 'chat-1', project_id: 'project-1', title: '部署步骤', chat_profile_id: 'chat-profile',
  thinking_enabled: false, thinking_effort: 'medium',
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}
const project = {
  id: 'project-1', name: 'my-rag', root_path: 'D:\\my-rag', archived_at: null,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z', knowledge_bases: [],
}
const profile: ModelProfile = {
  id: 'chat-profile', name: 'API 模型', kind: 'chat', provider: 'openai',
  base_url: 'https://api.example.com/v1', model: 'large-chat', dimensions: null,
  context_window: 128000, max_output_tokens: 16000, is_enabled: true, is_default: true,
  has_api_key: true, is_local: false, created_at: '2026-07-14T00:00:00Z',
}

describe('ChatPanel model selection', () => {
  it('requires reselection for a disabled current model without silently switching', async () => {
    const props = {
      project,
      knowledgeBases: [kb],
      conversationId: conversation.id,
      conversations: [conversation],
      refreshConversations: vi.fn().mockResolvedValue(undefined),
      upsertConversation: vi.fn(),
    }
    const { rerender } = render(<MemoryRouter><ChatPanel {...props} profiles={[]} /></MemoryRouter>)

    expect(await screen.findByText('当前会话使用的模型已被禁用，请重新选择模型。')).toBeInTheDocument()
    expect(screen.getByLabelText('模型')).toHaveTextContent('未选择')

    rerender(<MemoryRouter><ChatPanel {...props} profiles={[profile]} /></MemoryRouter>)
    await waitFor(() => expect(screen.queryByText('当前会话使用的模型已被禁用，请重新选择模型。')).not.toBeInTheDocument())
    expect(screen.getByLabelText('模型')).toHaveTextContent('API 模型')
  })
})
