import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../app/App'

describe('App', () => {
  let knowledgeBases: object[]
  let projects: object[]
  let conversations: object[]
  let knowledgeBaseDeleteStatus: number
  let knowledgeBasesRequest: Promise<object[]> | null
  let projectsRequest: Promise<object[]> | null
  let modelProfilesRequest: Promise<object[]> | null

  beforeEach(() => {
    localStorage.clear()
    knowledgeBases = []
    projects = []
    conversations = []
    knowledgeBaseDeleteStatus = 204
    knowledgeBasesRequest = null
    projectsRequest = null
    modelProfilesRequest = null
    vi.stubGlobal('fetch', vi.fn((input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE' && url.includes('/knowledge-bases/')) {
        const body = knowledgeBaseDeleteStatus === 204 ? null : JSON.stringify({ detail: { message: '知识库仍被活动运行使用' } })
        return Promise.resolve(new Response(body, { status: knowledgeBaseDeleteStatus, headers: body ? { 'Content-Type': 'application/json' } : undefined }))
      }
      if (url.endsWith('/knowledge-bases') && (init?.method || 'GET') === 'GET') {
        return (knowledgeBasesRequest || Promise.resolve(knowledgeBases)).then((items) => new Response(JSON.stringify(items), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (url.endsWith('/projects') && (init?.method || 'GET') === 'GET') {
        return (projectsRequest || Promise.resolve(projects)).then((items) => new Response(JSON.stringify(items), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (url.endsWith('/model-profiles') && (init?.method || 'GET') === 'GET') {
        return (modelProfilesRequest || Promise.resolve([])).then((items) => new Response(JSON.stringify(items), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      const data = url.includes('/auth/me')
        ? { username: 'admin', is_admin: true, must_change_password: false }
        : url.includes('/retrieval/debug')
          ? { original_query: '测试问题', standalone_question: '测试问题', route: 'hybrid', intent: 'fact', subqueries: [], candidates: [], selected_evidence: [], model_calls: [], timings: {}, elapsed_ms: 5 }
        : url.includes('/health')
          ? { status: 'ok', database: true, ollama: false, ollama_enabled: false, chat_model: 'qwen3.5:4b', embedding_model: 'qwen3-embedding:0.6b-rag', rag_state: 'ready', rag_error: '', embedding_ready: true, reranker_ready: true }
          : url.endsWith('/projects')
              ? projects
            : url.endsWith('/conversations')
              ? conversations
              : []
      return Promise.resolve(new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    }))
  })
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it('renders the local knowledge dashboard', async () => {
    render(<MemoryRouter><App /></MemoryRouter>)
    expect(await screen.findByText('你的本地知识工作台')).toBeInTheDocument()
    expect(screen.getByText('创建第一个知识库')).toBeInTheDocument()
    expect(await screen.findByText('后端已连接')).toBeInTheDocument()
    expect(screen.queryByText(/Ollama 已连接/)).not.toBeInTheDocument()
    expect(screen.getByText('未启用')).toHaveAttribute('data-state', 'inactive')
    expect(screen.getByText('已就绪')).toHaveAttribute('data-state', 'ok')
  })

  it('does not report an empty library before the initial list has loaded', async () => {
    let resolveKnowledgeBases!: (items: object[]) => void
    knowledgeBasesRequest = new Promise((resolve) => { resolveKnowledgeBases = resolve })
    render(<MemoryRouter><App /></MemoryRouter>)

    expect(await screen.findByText('正在读取知识库…')).toBeInTheDocument()
    expect(screen.queryByText('创建第一个知识库')).not.toBeInTheDocument()
    await act(async () => { resolveKnowledgeBases([]); await knowledgeBasesRequest })
    expect(await screen.findByText('创建第一个知识库')).toBeInTheDocument()
  })

  it('does not report a deep-linked project missing while application data is loading', async () => {
    let resolveProjects!: (items: object[]) => void
    projectsRequest = new Promise((resolve) => { resolveProjects = resolve })
    const project = { id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }
    render(<MemoryRouter initialEntries={['/projects/project-1/chat']}><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '正在读取项目' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '添加项目' })).toBeDisabled()
    expect(screen.queryByRole('heading', { name: '项目不存在或已归档' })).not.toBeInTheDocument()
    await act(async () => { resolveProjects([project]); await projectsRequest })
    expect(await screen.findByText('开始处理这个项目')).toBeInTheDocument()
  })

  it('does not classify a project as unavailable when only model profiles fail', async () => {
    let rejectProfiles!: (reason: Error) => void
    modelProfilesRequest = new Promise((_, reject) => { rejectProfiles = reject })
    projects = [{ id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter initialEntries={['/projects/project-1/chat']}><App /></MemoryRouter>)

    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).endsWith('/model-profiles'))).toBe(true))
    await act(async () => { rejectProfiles(new Error('模型配置服务不可用')); await Promise.resolve() })
    expect(await screen.findByText('开始处理这个项目')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '项目加载失败' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('模型配置加载失败：模型配置服务不可用')
  })

  it('renders an explicit not-found page for unknown routes', async () => {
    render(<MemoryRouter initialEntries={['/old-chat-route']}><App /></MemoryRouter>)
    expect(await screen.findByRole('heading', { name: '页面不存在' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '返回知识库' })).toHaveAttribute('href', '/knowledge-bases')
  })

  it('shows a missing knowledge base only after the initial list resolves', async () => {
    let resolveKnowledgeBases!: (items: object[]) => void
    knowledgeBasesRequest = new Promise((resolve) => { resolveKnowledgeBases = resolve })
    render(<MemoryRouter initialEntries={['/knowledge-bases/deleted/documents']}><App /></MemoryRouter>)

    expect(await screen.findByText('正在读取知识库')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '知识库不存在' })).not.toBeInTheDocument()
    await act(async () => { resolveKnowledgeBases([]); await knowledgeBasesRequest })
    expect(await screen.findByRole('heading', { name: '知识库不存在' })).toBeInTheDocument()
  })

  it('surfaces an initial knowledge-base list failure instead of loading forever', async () => {
    let rejectKnowledgeBases!: (reason: Error) => void
    knowledgeBasesRequest = new Promise((_, reject) => { rejectKnowledgeBases = reject })
    render(<MemoryRouter initialEntries={['/knowledge-bases/deleted/documents']}><App /></MemoryRouter>)

    expect(await screen.findByText('正在读取知识库')).toBeInTheDocument()
    await act(async () => { rejectKnowledgeBases(new Error('知识库列表加载失败')); await Promise.resolve() })
    expect(await screen.findByRole('heading', { name: '无法读取知识库' })).toBeInTheDocument()
    expect(screen.getByText('知识库列表加载失败')).toBeInTheDocument()
  })

  it('keeps knowledge global and nests conversations under projects', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    projects = [{ id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null, knowledge_bases: [{ id: 'kb-1', name: '项目资料' }], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', permission_mode: 'auto', agent_mode: 'default', archived_at: null, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    const { container } = render(<MemoryRouter><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '项目资料' })).toBeInTheDocument()
    expect(container.querySelector('.kb-card-link')).toHaveAttribute('href', '/knowledge-bases/kb-1/documents')
    expect(container.querySelector('.kb-start-chat')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '展开 provenact' }))
    expect(screen.getByRole('link', { name: '部署步骤' })).toHaveAttribute('href', '/projects/project-1/chat/chat-1')
  })

  it('animates the icon for a conversation with an active run', async () => {
    projects = [{ id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '正在执行', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', permission_mode: 'auto', agent_mode: 'default', active_run_status: 'running', archived_at: null, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter><App /></MemoryRouter>)

    fireEvent.click(await screen.findByRole('button', { name: '展开 provenact' }))
    const running = screen.getByLabelText('正在运行')
    expect(running).toHaveClass('spin', 'conversation-run-icon')
    expect(running.closest('a')).toHaveTextContent('正在执行')
  })

  it('keeps retrieval and evaluation scoped to the knowledge-base route', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    const { unmount } = render(<MemoryRouter initialEntries={['/knowledge-bases/kb-1/retrieval']}><App /></MemoryRouter>)

    expect(await screen.findByRole('heading', { name: '检索调试' })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: '知识库功能' })).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: '知识库' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '评测' })).toHaveAttribute('href', '/knowledge-bases/kb-1/evaluations')
    fireEvent.change(screen.getByRole('textbox', { name: '检索问题' }), { target: { value: '测试问题' } })
    fireEvent.click(screen.getByRole('button', { name: '运行检索' }))
    await waitFor(() => {
      const debugCall = vi.mocked(fetch).mock.calls.find(([input]) => String(input).includes('/retrieval/debug'))
      expect(JSON.parse(String(debugCall?.[1]?.body))).toMatchObject({ knowledge_base_id: 'kb-1', query: '测试问题' })
    })
    unmount()

    render(<MemoryRouter initialEntries={['/knowledge-bases/kb-1/evaluations']}><App /></MemoryRouter>)
    expect(await screen.findByRole('heading', { name: '评测实验' })).toBeInTheDocument()
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([input]) => String(input).includes('/evaluations/datasets?knowledge_base_id=kb-1'))).toBe(true))
    expect(screen.queryByRole('combobox', { name: '知识库' })).not.toBeInTheDocument()
  })

  it('keeps chat selection exclusive and closes search after navigation', async () => {
    knowledgeBases = [{ id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    projects = [{ id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '部署步骤', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', permission_mode: 'auto', agent_mode: 'default', archived_at: null, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
    render(<MemoryRouter initialEntries={['/projects/project-1/chat/chat-1']}><App /></MemoryRouter>)

    const conversationLink = await screen.findByRole('link', { name: '部署步骤' })
    const project = conversationLink.closest('.project-item')
    expect(project).not.toHaveClass('active')
    expect(project?.querySelector('.start-chat-link')).not.toBeInTheDocument()
    expect(conversationLink.closest('.conversation-row')).toHaveClass('active')

    fireEvent.click(screen.getByRole('button', { name: '搜索项目和对话' }))
    expect(screen.getByPlaceholderText('搜索项目或对话')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: '供应商设置' }))
    await waitFor(() => expect(screen.queryByPlaceholderText('搜索项目或对话')).not.toBeInTheDocument())
  })

  it('does not open a conversation through a different project route', async () => {
    projects = [
      { id: 'project-1', name: '项目 A', root_path: 'D:\\project-a', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' },
      { id: 'project-2', name: '项目 B', root_path: 'D:\\project-b', archived_at: null, knowledge_bases: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' },
    ]
    conversations = [{ id: 'chat-1', project_id: 'project-1', title: '项目 A 对话', chat_profile_id: null, thinking_enabled: false, thinking_effort: 'medium', permission_mode: 'auto', agent_mode: 'default', archived_at: null, created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }]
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

  it('does not let a stale knowledge-base poll resurrect a deleted item', async () => {
    const knowledgeBase = { id: 'kb-1', name: '项目资料', description: '测试知识库', embedding_profile_id: 'embedding-1', evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready', created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z' }
    knowledgeBases = [knowledgeBase]
    let poll!: () => void
    vi.spyOn(window, 'setInterval').mockImplementation((handler) => { poll = handler as () => void; return 1 })
    render(<MemoryRouter><App /></MemoryRouter>)
    expect(await screen.findByRole('heading', { name: '项目资料' })).toBeInTheDocument()

    let resolvePoll!: (items: object[]) => void
    knowledgeBasesRequest = new Promise((resolve) => { resolvePoll = resolve })
    act(() => poll())
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith('/knowledge-bases'))).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: '删除知识库' }))
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))
    await waitFor(() => expect(screen.queryByRole('heading', { name: '项目资料' })).not.toBeInTheDocument())

    await act(async () => { resolvePoll([knowledgeBase]); await knowledgeBasesRequest })
    expect(screen.queryByRole('heading', { name: '项目资料' })).not.toBeInTheDocument()
  })
})
