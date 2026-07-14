import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../app/App'

describe('App', () => {
  let knowledgeBases: object[]
  let conversations: object[]

  beforeEach(() => {
    localStorage.clear()
    knowledgeBases = []
    conversations = []
    vi.stubGlobal('fetch', vi.fn((input: string | URL | Request) => {
      const url = String(input)
      const data = url.includes('/auth/me')
        ? { username: 'admin', is_admin: true, must_change_password: false }
        : url.includes('/health')
          ? { status: 'ok', database: true, ollama: false, ollama_enabled: false, chat_model: 'qwen3.5:4b', embedding_model: 'qwen3-embedding:0.6b-rag', rag_state: 'ready', rag_error: '', embedding_ready: true, reranker_ready: true }
          : url.endsWith('/knowledge-bases')
            ? knowledgeBases
            : url.endsWith('/conversations')
              ? conversations
              : []
      return Promise.resolve(new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    }))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('renders the local knowledge dashboard', async () => {
    render(<MemoryRouter><App /></MemoryRouter>)
    expect(await screen.findByText('你的本地知识工作台')).toBeInTheDocument()
    expect(screen.getByText('创建第一个知识库')).toBeInTheDocument()
    expect(await screen.findByText('后端已连接')).toBeInTheDocument()
    expect(screen.queryByText(/Ollama 已连接/)).not.toBeInTheDocument()
  })

  it('routes knowledge cards to documents and nests conversations in the sidebar', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', knowledge_base_id: 'kb-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    const { container } = render(<MemoryRouter><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '项目资料' })).toBeInTheDocument()
    expect(container.querySelector('.kb-card-link')).toHaveAttribute('href', '/kb/kb-1/documents')
    expect(container.querySelector('.kb-start-chat')).toHaveAttribute('href', '/kb/kb-1/chat')

    fireEvent.click(screen.getByRole('button', { name: '展开 项目资料' }))
    expect(screen.getByRole('link', { name: '部署步骤' })).toHaveAttribute('href', '/kb/kb-1/chat/chat-1')
  })

  it('keeps chat selection exclusive and closes search after navigation', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', knowledge_base_id: 'kb-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter initialEntries={['/kb/kb-1/chat/chat-1']}><App /></MemoryRouter>)

    const conversationLink = await screen.findByRole('link', { name: '部署步骤' })
    const project = conversationLink.closest('.project-item')
    expect(project).not.toHaveClass('active')
    expect(project?.querySelector('.start-chat-link')).not.toHaveClass('active')
    expect(conversationLink.closest('.conversation-row')).toHaveClass('active')

    fireEvent.click(screen.getByRole('button', { name: '搜索知识库和对话' }))
    expect(screen.getByPlaceholderText('搜索知识库或对话')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: '模型设置' }))
    await waitFor(() => expect(screen.queryByPlaceholderText('搜索知识库或对话')).not.toBeInTheDocument())
  })
})
