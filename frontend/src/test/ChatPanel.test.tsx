import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ChatPanel } from '../features/chat/ChatPanel'
import {
  ApiError, api, cancelFollowUpEdit, createRun, enqueueFollowUp, getFollowUps, getRun,
  getRunEvents, steerRun, streamRun, updateFollowUp,
} from '../shared/api'
import type {
  Conversation, ConversationRun, FollowUp, KnowledgeBase, Message, ModelProfile,
  RunAccepted, RunEvent, SkillSummary,
} from '../shared/types'

vi.mock('../shared/api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../shared/api')>(),
  api: vi.fn(() => Promise.resolve([])),
  previewProjectContext: vi.fn(() => Promise.resolve({
    context_window: 128000, input_limit: 108000, remaining_tokens: 107000,
    scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
    used_tokens: 1000, system_tokens: 1000, semantic_tokens: 0, tool_schema_tokens: 0,
    model_visible_tokens: 1000, active_run_id: null, generation_id: 'generation-1',
    context_epoch: 0, compaction_trigger_tokens: 88000, compaction_target_tokens: 32400,
    compaction_trigger_ratio: 81.48, compaction_target_ratio: 30,
    dialogue_tokens: 0, historical_tool_context_tokens: 0,
    skill_catalog_tokens: 0, active_skill_tokens: 0, active_tool_context_tokens: 0, tool_min_tokens: 0,
    output_tokens: 16000, safety_tokens: 4000,
    generation: 1,
    total_input_tokens: 0, total_cached_input_tokens: 0,
    agent_input_tokens: 0, agent_cached_input_tokens: 0,
  })),
  browseProject: vi.fn(),
  createRun: vi.fn(),
  getRun: vi.fn(),
  getRunEvents: vi.fn().mockResolvedValue([]),
  streamRun: vi.fn(),
  getFollowUps: vi.fn(() => Promise.resolve([])),
  enqueueFollowUp: vi.fn(),
  beginFollowUpEdit: vi.fn(),
  updateFollowUp: vi.fn(),
  cancelFollowUpEdit: vi.fn(),
  deleteFollowUp: vi.fn(),
  steerRun: vi.fn(),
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
  permission_mode: 'auto',
  agent_mode: 'default',
  archived_at: null,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}
const project = {
  id: 'project-1', name: 'provenact', root_path: 'D:\\provenact', archived_at: null,
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z', knowledge_bases: [],
}
const profile: ModelProfile = {
  id: 'chat-profile', name: 'API 模型', kind: 'chat', provider: 'openai',
  base_url: 'https://api.example.com/v1', model: 'large-chat', dimensions: null,
  context_window: 128000, max_output_tokens: 16000, is_enabled: true, is_default: true,
  supports_vision: true,
  has_api_key: true, is_local: false, created_at: '2026-07-14T00:00:00Z',
}
const activeRun: ConversationRun = {
  id: 'run-1', conversation_id: conversation.id, user_message_id: 'user-1', assistant_message_id: 'assistant-1',
  retry_of_run_id: null,
  workspace_change_count: 0, can_revert: false, reverted_at: null,
  status: 'running', stage: 'answer', generation_id: 'generation-1',
  initial_generation_id: 'generation-1', context_epoch: 0, context_used_tokens: 1000,
  model_profile_id: profile.id, thinking_effort: 'off',
  permission_mode: 'auto',
  agent_mode: 'default',
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
  workspace_root: project.root_path, max_tool_calls: 24, tool_calls_used: 0, tool_execution_count: 0,
  current_activity: '正在回答',
  input_tokens: 0, output_tokens: 0, reasoning_tokens: 0, cached_input_tokens: 0, model_calls: 1, peak_input_tokens: 0,
  active_skill: null, tool_schema_tokens: 0, tool_schema_hash: 'a'.repeat(64),
  tool_protocol_version: 4,
  skill_catalog_tokens: 0, active_skill_tokens: 0, context_tail_tokens: 0,
  error: null, pending_approvals: [],
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:01Z', started_at: '2026-07-14T00:00:00Z', finished_at: null,
}
const reviewSkill: SkillSummary = {
  name: 'review', description: '检查代码', version: '1', argument_hint: '[范围]',
  when_to_use: '需要代码审查时', allowed_tools: ['read_file'], user_invocable: true,
  model_invocable: true, source: 'project', relative_path: '.claude/skills/review/SKILL.md', paths: [],
  sha256: 'a'.repeat(64), enabled: true, valid: true, removable: true, errors: [], shadowed_source: null,
}
const queuedFollowUp: FollowUp = {
  id: 'followup-1', conversation_id: conversation.id,
  mode: 'queue', status: 'pending', composer_text: '下一步',
  mentions: [], model_profile_id: profile.id, thinking_effort: 'off',
  permission_mode: 'auto', agent_mode: 'default', requested_skill: null, skill_arguments: '', attachments: [],
  created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:00Z',
}

describe('ChatPanel model selection', () => {
  beforeEach(() => {
    vi.mocked(api).mockReset(); vi.mocked(api).mockResolvedValue([] as never)
    vi.mocked(createRun).mockReset()
    vi.mocked(getRun).mockReset()
    vi.mocked(getRunEvents).mockReset(); vi.mocked(getRunEvents).mockResolvedValue([])
    vi.mocked(streamRun).mockReset()
    vi.mocked(getFollowUps).mockReset(); vi.mocked(getFollowUps).mockResolvedValue([])
    vi.mocked(enqueueFollowUp).mockReset()
    vi.mocked(updateFollowUp).mockReset()
    vi.mocked(cancelFollowUpEdit).mockReset()
    vi.mocked(steerRun).mockReset()
  })

  it('requires reselection for a disabled current model without silently switching', async () => {
    const props = {
      project,
      knowledgeBases: [kb],
      conversationId: conversation.id,
      conversations: [conversation],
      skills: [],
      refreshConversations: vi.fn().mockResolvedValue(undefined),
      upsertConversation: vi.fn(),
    }
    const { rerender } = render(<MemoryRouter><ChatPanel {...props} profiles={[]} /></MemoryRouter>)

    expect(await screen.findByText('当前会话使用的模型已被禁用，请重新选择模型。')).toBeInTheDocument()
    expect(screen.getByLabelText('模型')).toHaveTextContent('选择模型')

    rerender(<MemoryRouter><ChatPanel {...props} profiles={[profile]} /></MemoryRouter>)
    await waitFor(() => expect(screen.queryByText('当前会话使用的模型已被禁用，请重新选择模型。')).not.toBeInTheDocument())
    expect(screen.getByLabelText('模型')).toHaveTextContent('large-chat')
  })

  it('shows a history load failure instead of an empty-conversation welcome', async () => {
    vi.mocked(api).mockRejectedValue(new Error('历史服务暂时不可用'))
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    expect(await screen.findByText('加载对话失败：历史服务暂时不可用')).toBeInTheDocument()
    expect(screen.queryByText('开始处理这个项目')).not.toBeInTheDocument()
    expect(screen.getByRole('textbox')).toBeDisabled()
  })

  it('shares a terminal refresh between the SSE result and delayed snapshot without losing the final message', async () => {
    const initialMessage: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    const finalMessage: Message = { ...initialMessage, content: '最终答案已持久化', status: 'succeeded', run_status: 'succeeded' }
    let messageLoads = 0
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/messages')) return Promise.resolve([] as never)
      messageLoads += 1
      if (messageLoads === 1) return Promise.resolve([initialMessage] as never)
      return new Promise((resolve) => window.setTimeout(() => resolve([finalMessage] as never), 120))
    })
    vi.mocked(getRun).mockResolvedValueOnce(activeRun).mockResolvedValue({ ...activeRun, status: 'succeeded', finished_at: '2026-07-14T00:00:02Z' })
    vi.mocked(streamRun).mockImplementation(async (_runId, _afterId, onEvent) => {
      onEvent({ id: 1, event_type: 'progress', status: 'running', title: '生成回答', detail: '', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z' })
      await new Promise((resolve) => window.setTimeout(resolve, 90))
      return 1
    })

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    expect(await screen.findByText('最终答案已持久化')).toBeInTheDocument()
    expect(messageLoads).toBe(2)
  })

  it('does not refetch the full run for assistant text deltas', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    let emit!: (event: RunEvent) => void
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(streamRun).mockImplementation((_runId, _afterId, onEvent) => {
      emit = onEvent
      return new Promise(() => undefined)
    })

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)
    await waitFor(() => expect(streamRun).toHaveBeenCalledOnce())
    expect(getRun).toHaveBeenCalledOnce()

    act(() => emit({
      id: 1, event_type: 'assistant_stream_delta', status: 'answer', title: '生成回答',
      detail: '正在实时生成回答', fields: [], citations: [], tool: null,
      created_at: '2026-07-14T00:00:01Z',
    }))
    await new Promise((resolve) => window.setTimeout(resolve, 120))

    expect(getRun).toHaveBeenCalledOnce()
    expect(await screen.findByText('正在实时生成回答')).toBeInTheDocument()
  })

  it('restores the latest completed model stage after refreshing an active run', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    const persistedProgress: RunEvent = {
      id: 7, event_type: 'assistant_stream_finished', status: 'continued', title: '阶段说明',
      detail: '已定位订单串账根因，正在运行集成验证。', fields: [], citations: [], tool: null,
      created_at: '2026-07-14T00:00:01Z',
    }
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(getRunEvents).mockResolvedValue([persistedProgress])
    vi.mocked(streamRun).mockImplementation(() => new Promise(() => undefined))

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    expect(await screen.findByText('已定位订单串账根因，正在运行集成验证。')).toBeInTheDocument()
    expect(screen.queryByText('已定位订单串账根因，正在运行集成验证。', { selector: '.message-body > div' })).not.toBeInTheDocument()
  })

  it('refreshes the authoritative tool count instead of incrementing every finished event', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    let resolveSnapshot!: (value: ConversationRun) => void
    const snapshot = new Promise<ConversationRun>((resolve) => { resolveSnapshot = resolve })
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValueOnce(activeRun).mockImplementation(() => snapshot)
    vi.mocked(streamRun).mockImplementation(async (_runId, _afterId, onEvent) => {
      const event: RunEvent = {
        id: 1,
        event_type: 'tool_finished',
        status: 'failed',
        title: '读取文件',
        detail: '预算不足，未执行',
        fields: [],
        citations: [],
        tool: {
          id: 'tool-1', call_id: 'call-1', tool_name: 'read_file', display_name: '读取文件',
          status: 'error', summary: '', elapsed_ms: 0, parameters: [], results: [], citations: [],
          error: '预算不足，未执行', error_code: '',
        },
        created_at: '2026-07-14T00:00:01Z',
      }
      onEvent(event)
      return await new Promise<number>(() => undefined)
    })

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    expect(await screen.findByText(/工具 0/)).toBeInTheDocument()
    await act(async () => { resolveSnapshot({ ...activeRun, tool_execution_count: 1 }); await snapshot })
    expect(await screen.findByText(/工具 1/)).toBeInTheDocument()
  })

  it('keeps the composer locked while a slash-command mutation is pending', async () => {
    let resolveRename!: (value: Conversation) => void
    const rename = new Promise<Conversation>((resolve) => { resolveRename = resolve })
    vi.mocked(api).mockImplementation((path, options) => (
      path.endsWith(`/conversations/${conversation.id}`) && options?.method === 'PATCH'
        ? rename
        : Promise.resolve([])
    ) as never)
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())

    fireEvent.change(composer, { target: { value: '/rename 新名称' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    await waitFor(() => expect(composer).toBeDisabled())
    expect(screen.getByRole('button', { name: '模型' })).toBeDisabled()
    await act(async () => { resolveRename({ ...conversation, title: '新名称' }); await rename })
    await waitFor(() => expect(composer).toBeEnabled())
  })

  it('persists the selected run mode without creating a run', async () => {
    const planned = { ...conversation, agent_mode: 'plan' as const }
    vi.mocked(api).mockImplementation((path, options) => {
      if (path === `/conversations/${conversation.id}` && options?.method === 'PATCH') {
        return Promise.resolve(planned as never)
      }
      return Promise.resolve([] as never)
    })
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    await waitFor(() => expect(screen.getByLabelText('添加')).toBeEnabled())
    fireEvent.click(screen.getByLabelText('添加'))
    fireEvent.click(screen.getByRole('button', { name: /计划模式/ }))

    await waitFor(() => expect(api).toHaveBeenCalledWith(
      `/conversations/${conversation.id}`,
      { method: 'PATCH', body: JSON.stringify({ agent_mode: 'plan' }) },
    ))
    expect(createRun).not.toHaveBeenCalled()
  })

  it('only switches mode after a completed Plan run', async () => {
    const planConversation = { ...conversation, agent_mode: 'plan' as const }
    const planRun = {
      ...activeRun,
      agent_mode: 'plan' as const,
      status: 'succeeded' as const,
      finished_at: '2026-07-14T00:00:02Z',
    }
    const message: Message = {
      id: planRun.assistant_message_id,
      role: 'assistant',
      content: '# 实施计划',
      citations: [],
      references: [],
      attachments: [],
      run_id: planRun.id,
    }
    vi.mocked(api).mockImplementation((path, options) => {
      if (path.includes('/messages')) return Promise.resolve([message] as never)
      if (path === `/conversations/${conversation.id}` && options?.method === 'PATCH') {
        return Promise.resolve(conversation as never)
      }
      return Promise.resolve([] as never)
    })
    vi.mocked(getRun).mockResolvedValue(planRun)
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[planConversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    fireEvent.click(await screen.findByRole('button', { name: /计划完成/ }))

    await waitFor(() => expect(api).toHaveBeenCalledWith(
      `/conversations/${conversation.id}`,
      { method: 'PATCH', body: JSON.stringify({ agent_mode: 'default' }) },
    ))
    expect(createRun).not.toHaveBeenCalled()
  })

  it('sends a dynamic Skill command as a structured run request', async () => {
    const userMessage: Message = { id: 'user-1', role: 'user', content: 'backend', citations: [], references: [], attachments: [] }
    let messageLoads = 0
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/messages')) return Promise.resolve([] as never)
      messageLoads += 1
      return Promise.resolve((messageLoads > 1 ? [userMessage] : []) as never)
    })
    vi.mocked(createRun).mockResolvedValue({
      run: { ...activeRun, active_skill: { name: 'review', version: '1', source: 'project', sha256: 'a'.repeat(64), invocation: 'manual' }, status: 'succeeded', finished_at: '2026-07-14T00:00:02Z' },
      user_message_id: 'user-1',
      assistant_message_id: 'assistant-1',
      warnings: [],
    })
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[reviewSkill]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())

    fireEvent.change(composer, { target: { value: '/review backend' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    await waitFor(() => expect(createRun).toHaveBeenCalledWith(conversation.id, expect.objectContaining({
      content: 'backend',
      requested_skill: 'review',
      skill_arguments: 'backend',
      attachment_ordinals: [],
    }), []))
    expect(await screen.findByText('backend')).toBeInTheDocument()
    expect(screen.getByText('review')).toBeInTheDocument()
  })

  it('keeps a plus-selected Skill and its user text together after sending', async () => {
    const userMessage: Message = { id: 'user-1', role: 'user', content: '检查这里', citations: [], references: [], attachments: [] }
    let messageLoads = 0
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/messages')) return Promise.resolve([] as never)
      messageLoads += 1
      return Promise.resolve((messageLoads > 1 ? [userMessage] : []) as never)
    })
    vi.mocked(createRun).mockResolvedValue({
      run: { ...activeRun, active_skill: { name: 'review', version: '1', source: 'project', sha256: 'a'.repeat(64), invocation: 'manual' }, status: 'succeeded', finished_at: '2026-07-14T00:00:02Z' },
      user_message_id: 'user-1', assistant_message_id: 'assistant-1', warnings: [],
    })
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[reviewSkill]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())

    fireEvent.click(screen.getByLabelText('添加'))
    fireEvent.click(screen.getByRole('button', { name: /review/ }))
    fireEvent.change(composer, { target: { value: '检查这里' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    await waitFor(() => expect(createRun).toHaveBeenCalledWith(conversation.id, expect.objectContaining({
      content: '检查这里', requested_skill: 'review', skill_arguments: '检查这里',
    }), []))
    expect(await screen.findByText('检查这里')).toBeInTheDocument()
    expect(screen.getByText('review')).toBeInTheDocument()
  })

  it('joins a run started in another client and queues the original Skill request', async () => {
    const webUser: Message = { id: 'web-user', role: 'user', content: 'Web 正在处理', citations: [], references: [], attachments: [], run_id: activeRun.id }
    const webAssistant: Message = { id: 'web-assistant', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    let messageLoads = 0
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/messages')) return Promise.resolve([] as never)
      messageLoads += 1
      return Promise.resolve((messageLoads > 1 ? [webUser, webAssistant] : []) as never)
    })
    vi.mocked(createRun).mockRejectedValue(new ApiError(
      '当前会话已有运行中的任务', 409,
      { code: 'run_already_active', message: '当前会话已有运行中的任务' },
    ))
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(streamRun).mockImplementation(() => new Promise(() => undefined))
    vi.mocked(enqueueFollowUp).mockResolvedValue({
      ...queuedFollowUp,
      composer_text: '检查并发',
      requested_skill: 'review', skill_arguments: '检查并发',
    })
    const refreshConversations = vi.fn().mockResolvedValue(undefined)
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[reviewSkill]} refreshConversations={refreshConversations} upsertConversation={vi.fn()} /></MemoryRouter>)
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())

    fireEvent.change(composer, { target: { value: '/review 检查并发' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    await waitFor(() => expect(enqueueFollowUp).toHaveBeenCalledWith(
      conversation.id,
      expect.objectContaining({
        content: '检查并发', composer_text: '检查并发',
        requested_skill: 'review', skill_arguments: '检查并发',
      }),
      [],
    ))
    expect(await screen.findByText('已接入当前运行，输入已加入待处理。')).toBeInTheDocument()
    expect(screen.getByLabelText('排队消息')).toHaveTextContent('检查并发')
    expect(composer).toHaveValue('')
    await waitFor(() => expect(streamRun).toHaveBeenCalledWith(activeRun.id, 0, expect.any(Function), expect.any(AbortSignal)))
  })

  it('shows the user message before run creation finishes', async () => {
    const userMessage: Message = { id: 'user-1', role: 'user', content: '立即显示', citations: [], references: [], attachments: [] }
    let messageLoads = 0
    let resolveRun!: (value: RunAccepted) => void
    vi.mocked(api).mockImplementation((path) => {
      if (!path.includes('/messages')) return Promise.resolve([] as never)
      messageLoads += 1
      return Promise.resolve((messageLoads > 1 ? [userMessage] : []) as never)
    })
    vi.mocked(createRun).mockReturnValue(new Promise((resolve) => { resolveRun = resolve }))
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)
    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toBeEnabled())

    fireEvent.change(composer, { target: { value: '立即显示' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    expect(screen.getByText('立即显示')).toBeInTheDocument()
    expect(composer).toHaveValue('')
    await act(async () => resolveRun({ run: activeRun, user_message_id: 'user-1', assistant_message_id: 'assistant-1', warnings: [] }))
    await waitFor(() => expect(createRun).toHaveBeenCalledOnce())
  })

  it('keeps the composer available for queued input while a run can still be stopped', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    vi.mocked(api).mockImplementation((path, options) => {
      if (path.includes('/messages')) return Promise.resolve([message] as never)
      if (path === `/runs/${activeRun.id}/cancel` && options?.method === 'POST') {
        return Promise.resolve({ ...activeRun, status: 'canceling' } as never)
      }
      return Promise.resolve([] as never)
    })
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(streamRun).mockImplementation(() => new Promise(() => undefined))

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    const stop = await screen.findByRole('button', { name: '停止回答' })
    expect(screen.queryByRole('button', { name: '取消回答' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('添加')).toBeEnabled()
    expect(screen.getByRole('textbox')).toBeEnabled()
    expect(screen.getByRole('button', { name: '加入队列' })).toBeDisabled()
    fireEvent.click(stop)
    await waitFor(() => expect(api).toHaveBeenCalledWith(`/runs/${activeRun.id}/cancel`, { method: 'POST' }))
  })

  it('queues active-run input with the visible configuration snapshot and clears it immediately', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(streamRun).mockImplementation(() => new Promise(() => undefined))
    vi.mocked(enqueueFollowUp).mockResolvedValue(queuedFollowUp)
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    const composer = await screen.findByRole('textbox')
    fireEvent.change(composer, { target: { value: '下一步' } })
    fireEvent.click(screen.getByRole('button', { name: '加入队列' }))

    await waitFor(() => expect(enqueueFollowUp).toHaveBeenCalledWith(conversation.id, expect.objectContaining({
      content: '下一步', composer_text: '下一步', chat_profile_id: profile.id,
      thinking_effort: 'off', permission_mode: 'auto',
    }), []))
    expect(composer).toHaveValue('')
    expect(screen.getByLabelText('排队消息')).toHaveTextContent('下一步')
  })

  it('holds the single follow-up slot until guidance is applied', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    const steering = { ...queuedFollowUp, mode: 'steer' as const }
    let emitGuidance!: () => void
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(getFollowUps).mockResolvedValueOnce([steering]).mockResolvedValue([])
    vi.mocked(streamRun).mockImplementation((_runId, _afterId, onEvent) => {
      emitGuidance = () => onEvent({
        id: 1, event_type: 'guidance_applied', status: 'succeeded', title: '已应用用户引导',
        detail: '改为检查部署流程', fields: [], citations: [], tool: null,
        created_at: '2026-07-14T00:00:01Z',
      })
      return new Promise(() => undefined)
    })

    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(screen.getByLabelText('排队消息')).toHaveTextContent('等待引导生效'))
    fireEvent.change(composer, { target: { value: '下一条' } })
    expect(screen.getByRole('button', { name: '加入队列' })).toBeDisabled()
    expect(composer).toHaveAttribute('placeholder', '已有一条待处理消息，可继续编辑下一条')

    act(() => emitGuidance())
    await waitFor(() => expect(getFollowUps).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('button', { name: '加入队列' })).toBeEnabled()
    expect(composer).toHaveValue('下一条')
  })

  it('keeps a draft intact when enqueueing fails', async () => {
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [], run_id: activeRun.id }
    vi.mocked(api).mockImplementation((path) => Promise.resolve(path.includes('/messages') ? [message] : []) as never)
    vi.mocked(getRun).mockResolvedValue(activeRun)
    vi.mocked(streamRun).mockImplementation(() => new Promise(() => undefined))
    vi.mocked(enqueueFollowUp).mockRejectedValue(new Error('当前已有一条排队或引导消息，请等待处理完成'))
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    const composer = await screen.findByRole('textbox')
    fireEvent.change(composer, { target: { value: '第二条' } })
    fireEvent.click(screen.getByRole('button', { name: '加入队列' }))

    expect(await screen.findByText('排队操作失败：当前已有一条排队或引导消息，请等待处理完成')).toBeInTheDocument()
    expect(composer).toHaveValue('第二条')
  })

  it('restores an editing item with stored attachments and saves it using current settings', async () => {
    const editing: FollowUp = {
      ...queuedFollowUp,
      status: 'editing',
      composer_text: '检查 @src',
      mentions: [{ start: 3, end: 7, label: 'src', reference: { kind: 'workspace_path', path: 'src' } }],
      thinking_effort: 'high',
      permission_mode: 'full_access',
      requested_skill: 'review',
      skill_arguments: '检查 @src',
      attachments: [{ id: 'attachment-1', ordinal: 1, display_name: 'old.txt', mime_type: 'text/plain', size_bytes: 3, is_image: false }],
    }
    vi.mocked(getFollowUps).mockResolvedValue([editing])
    vi.mocked(updateFollowUp).mockResolvedValue({ ...editing, status: 'pending', composer_text: '修改后' })
    render(<MemoryRouter><ChatPanel project={project} knowledgeBases={[]} conversationId={conversation.id} conversations={[conversation]} profiles={[profile]} skills={[reviewSkill]} refreshConversations={vi.fn().mockResolvedValue(undefined)} upsertConversation={vi.fn()} /></MemoryRouter>)

    const composer = await screen.findByRole('textbox')
    await waitFor(() => expect(composer).toHaveValue('检查 @src'))
    expect(screen.getByText('old.txt')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '移除 Skill review' })).toBeInTheDocument()
    fireEvent.change(composer, { target: { value: '修改后' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))

    await waitFor(() => expect(updateFollowUp).toHaveBeenCalledWith(conversation.id, editing.id, expect.objectContaining({
      composer_text: '修改后', content: '修改后', thinking_effort: 'off',
      permission_mode: 'auto', requested_skill: 'review', skill_arguments: '修改后',
      retained_attachments: [{ id: 'attachment-1', ordinal: 1 }],
    }), []))
    expect(composer).toHaveValue('')
  })
})
