import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../app/App'

describe('App', () => {
  let knowledgeBases: object[]
  let projects: object[]
  let conversations: object[]
  let knowledgeBaseDeleteStatus: number

  beforeEach(() => {
    localStorage.clear()
    knowledgeBases = []
    projects = []
    conversations = []
    knowledgeBaseDeleteStatus = 204
    vi.stubGlobal('fetch', vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE' && url.includes('/knowledge-bases/')) {
        const body = knowledgeBaseDeleteStatus === 204 ? null : JSON.stringify({ detail: { message: '知识库仍被活动运行使用' } })
        return Promise.resolve(new Response(body, { status: knowledgeBaseDeleteStatus, headers: body ? { 'Content-Type': 'application/json' } : undefined }))
      }
      const data = url.includes('/auth/me')
        ? { username: 'admin', is_admin: true, must_change_password: false }
        : url.includes('/health')
          ? { status: 'ok', database: true, ollama: false, ollama_enabled: false, chat_model: 'qwen3.5:4b', embedding_model: 'qwen3-embedding:0.6b-rag', rag_state: 'ready', rag_error: '', embedding_ready: true, reranker_ready: true }
          : url.endsWith('/knowledge-bases')
            ? knowledgeBases
            : url.endsWith('/projects')
              ? projects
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

  it('keeps knowledge global and nests conversations under projects', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    projects = [{ id: 'project-1', name: 'my-rag', root_path: 'D:\\my-rag', archived_at: null, knowledge_bases: [{ id: 'kb-1', name: '项目资料' }], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    const { container } = render(<MemoryRouter><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '项目资料' })).toBeInTheDocument()
    expect(container.querySelector('.kb-card-link')).toHaveAttribute('href', '/knowledge-bases/kb-1/documents')
    expect(container.querySelector('.kb-start-chat')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '展开 my-rag' }))
    expect(screen.getByRole('link', { name: '部署步骤' })).toHaveAttribute('href', '/projects/project-1/chat/chat-1')
  })

  it('keeps chat selection exclusive and closes search after navigation', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    projects = [{ id: 'project-1', name: 'my-rag', root_path: 'D:\\my-rag', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter initialEntries={['/projects/project-1/chat/chat-1']}><App /></MemoryRouter>)

    const conversationLink = await screen.findByRole('link', { name: '部署步骤' })
    const project = conversationLink.closest('.project-item')
    expect(project).not.toHaveClass('active')
    expect(project?.querySelector('.start-chat-link')).not.toHaveClass('active')
    expect(conversationLink.closest('.conversation-row')).toHaveClass('active')

    fireEvent.click(screen.getByRole('button', { name: '搜索项目和对话' }))
    expect(screen.getByPlaceholderText('搜索项目或对话')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: '模型设置' }))
    await waitFor(() => expect(screen.queryByPlaceholderText('搜索项目或对话')).not.toBeInTheDocument())
  })

  it('does not open a conversation through a different project route', async () => {
    projects = [
      { id: 'project-1', name: '项目 A', root_path: 'D:\\project-a', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' },
      { id: 'project-2', name: '项目 B', root_path: 'D:\\project-b', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' },
    ]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '项目 A 对话', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter initialEntries={['/projects/project-2/chat/chat-1']}><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '对话不属于当前项目' })).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/输入问题/)).not.toBeInTheDocument()
  })

  it('keeps knowledge deletion retryable when an active run blocks it', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    knowledgeBaseDeleteStatus = 409
    render(<MemoryRouter><App /></MemoryRouter>)

    await screen.findByRole('heading', { name: '项目资料' })
    fireEvent.click(screen.getByRole('button', { name: '删除知识库' }))
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))

    expect(await screen.findByText('知识库仍被活动运行使用')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: '删除知识库' })).toBeInTheDocument()
  })
})
