import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MessageCard } from '../features/chat/MessageCard'
import { RunDisclosure } from '../features/chat/RunDisclosure'
import { ToolExecutionDetails } from '../features/chat/ToolExecutionDetails'
import { getToolOutput } from '../shared/api'
import type { ConversationRun, Message, RunEvent } from '../shared/types'

vi.mock('../shared/api', () => ({
  getToolOutput: vi.fn(),
}))

const run: ConversationRun = {
  id: 'run-1', conversation_id: 'chat-1', user_message_id: 'user-1', assistant_message_id: 'assistant-1', retry_of_run_id: null,
  workspace_change_count: 1, can_revert: true, reverted_at: null,
  status: 'succeeded', stage: 'done', generation_id: 'generation-1',
  initial_generation_id: 'generation-1', context_epoch: 0, context_used_tokens: 1200,
  model_profile_id: 'profile-1', thinking_effort: 'high',
  permission_mode: 'auto',
  agent_mode: 'default',
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
  workspace_root: 'D:\\provenact', max_tool_calls: 64, tool_calls_used: 1, tool_execution_count: 2, current_activity: '完成',
  input_tokens: 100, output_tokens: 20, reasoning_tokens: 5, cached_input_tokens: 60, model_calls: 2, peak_input_tokens: 80,
  active_skill: null, tool_schema_tokens: 0, tool_schema_hash: 'a'.repeat(64),
  tool_protocol_version: 4,
  skill_catalog_tokens: 0, active_skill_tokens: 0, context_tail_tokens: 0,
  error: null, pending_approvals: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:02Z',
  started_at: '2026-07-14T00:00:00Z', finished_at: '2026-07-14T00:00:02Z',
}

const toolEvent: RunEvent = {
  id: 1, event_type: 'tool_finished', status: 'succeeded', title: '搜索知识库', detail: '找到证据', fields: [], citations: [],
  tool: {
    id: 'tool-1', call_id: 'call-1', tool_name: 'search_knowledge', display_name: '搜索知识库', status: 'completed',
    summary: '找到证据', elapsed_ms: 12, parameters: [], results: [], citations: [], error: null, error_code: '',
  },
  created_at: '2026-07-14T00:00:01Z',
}

describe('RunDisclosure', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('shows the chat timeline without duplicating the code-change action', () => {
    render(<RunDisclosure run={run} events={[toolEvent]} citationCount={1} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText(/调用 2 个工具/)).toBeInTheDocument()
    expect(screen.getByText('Default')).toHaveClass('run-mode-badge')
    expect(screen.queryByRole('button', { name: '回退本次源码改动' })).not.toBeInTheDocument()
  })

  it('keeps running tools inside the collapsible tool group', () => {
    const tools = [1, 2, 3, 4].map((id) => ({
      ...toolEvent,
      id,
      tool: {
        ...toolEvent.tool!,
        id: `tool-${id}`,
        call_id: `call-${id}`,
        display_name: `工具 ${id}`,
      },
    }))
    render(
      <RunDisclosure
        run={{ ...run, status: 'running', finished_at: null, current_activity: '正在验证 CUDA 训练结果' }}
        events={tools}
        progressText="已完成环境检查，正在验证 CUDA 训练结果"
        citationCount={0}
        onRestart={vi.fn()}
        onLoadEvents={vi.fn()}
      />,
    )

    expect(screen.getByText('已完成环境检查，正在验证 CUDA 训练结果')).toBeInTheDocument()
    const group = screen.getByText('工具详情').closest('details')!
    expect(group.open).toBe(false)
    expect(group.querySelectorAll('.tool-execution')).toHaveLength(4)
    expect(group).toHaveTextContent('工具 1')
    expect(group).toHaveTextContent('工具 4')
    expect(document.querySelector('.run-live-tools')).toBeNull()
  })

  it('treats naive backend timestamps as UTC and strips terminal control sequences', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-08-03T12:00:08Z'))
    vi.mocked(getToolOutput).mockResolvedValue('\u001b[32;1mcompleted\u001b[0m')
    const runningTool = { ...toolEvent.tool!, tool_name: 'shell', status: 'running' as const }
    const { rerender } = render(<ToolExecutionDetails tool={runningTool} startedAt="2026-08-03T12:00:00" />)
    expect(screen.getByText('已运行 8 秒')).toBeInTheDocument()

    vi.useRealTimers()
    rerender(<ToolExecutionDetails tool={{ ...runningTool, status: 'completed' }} startedAt="2026-08-03T12:00:00" />)
    fireEvent.click(screen.getByText('搜索知识库'))
    expect(await screen.findByText('completed')).toBeInTheDocument()
    expect(document.querySelector('.shell-output')).not.toHaveTextContent('[32;1m')
  })

  it('refreshes an expanded running shell and stops polling when collapsed', async () => {
    vi.useFakeTimers()
    vi.mocked(getToolOutput)
      .mockResolvedValueOnce('step 1')
      .mockResolvedValueOnce('step 1\nstep 2')
      .mockResolvedValueOnce('step 1\nstep 2\ndone')
    const runningTool = { ...toolEvent.tool!, tool_name: 'shell', display_name: '运行 Shell 命令', status: 'running' as const }
    const view = render(<ToolExecutionDetails tool={runningTool} startedAt="2026-08-03T12:00:00Z" />)

    expect(getToolOutput).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('运行 Shell 命令'))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText('step 1')).toBeInTheDocument()

    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(screen.getByText(/step 2/)).toBeInTheDocument()
    expect(getToolOutput).toHaveBeenCalledTimes(2)

    view.rerender(<ToolExecutionDetails tool={{ ...runningTool, status: 'completed' }} startedAt="2026-08-03T12:00:00Z" />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText(/done/)).toBeInTheDocument()
    expect(getToolOutput).toHaveBeenCalledTimes(3)

    fireEvent.click(screen.getByText('运行 Shell 命令'))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(getToolOutput).toHaveBeenCalledTimes(3)
  })

  it('loads events when a closed disclosure is opened', () => {
    const onLoadEvents = vi.fn()
    render(<RunDisclosure run={run} events={[]} citationCount={0} onRestart={vi.fn()} onLoadEvents={onLoadEvents} />)

    const details = screen.getByText(/调用 2 个工具/).closest('details')!
    details.open = true
    fireEvent(details, new Event('toggle'))
    expect(onLoadEvents).toHaveBeenCalledOnce()
  })

  it('hides synthetic empty notes but renders model narrative', () => {
    const notes: RunEvent[] = [
      { id: 2, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '模型本轮未返回可见说明；继续执行。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z' },
      { id: 3, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '先读取文件，再执行测试。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:02Z' },
    ]
    render(<RunDisclosure run={run} events={notes} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.queryByText(/模型本轮未返回可见说明/)).not.toBeInTheDocument()
    expect(screen.getByText(/先读取文件/)).toBeInTheDocument()
  })

  it('groups the tools below each process note so they can be collapsed together', () => {
    const note: RunEvent = { id: 2, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '先检查项目。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:00Z' }
    render(<RunDisclosure run={run} events={[note, { ...toolEvent, id: 3 }]} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    const group = screen.getByText('工具详情').closest('details')!
    expect(screen.getByText('先检查项目。').closest('summary')).toBeNull()
    expect(group.open).toBe(false)
    fireEvent.click(group.querySelector('summary')!)
    expect(group.open).toBe(true)
  })

  it('updates a background shell at its original timeline position', () => {
    const before: RunEvent = { id: 1, event_type: 'assistant_note', status: 'succeeded', title: '', detail: '启动训练任务。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:00Z' }
    const shell = { ...toolEvent.tool!, id: 'shell-task', call_id: 'shell-call', tool_name: 'shell', display_name: '运行 Shell 命令', status: 'running' as const }
    const started: RunEvent = { ...toolEvent, id: 2, event_type: 'tool_started', status: 'running', detail: '', tool: shell, created_at: '2026-07-14T00:00:01Z' }
    const yielded: RunEvent = { ...toolEvent, id: 3, event_type: 'tool_finished', detail: 'Shell 命令仍在运行', tool: shell, created_at: '2026-07-14T00:00:02Z' }
    const after: RunEvent = { id: 4, event_type: 'assistant_note', status: 'succeeded', title: '', detail: '继续编辑说明文件。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:03Z' }
    const edit: RunEvent = { ...toolEvent, id: 5, tool: { ...toolEvent.tool!, id: 'edit-after-shell', call_id: 'edit-call', tool_name: 'edit_file', display_name: '编辑文件' }, created_at: '2026-07-14T00:00:04Z' }
    const completed: RunEvent = {
      ...toolEvent,
      id: 6,
      event_type: 'runtime_task_finished',
      detail: 'Shell 命令退出码 0',
      tool: { ...shell, status: 'completed', summary: 'Shell 命令退出码 0', elapsed_ms: 2000 },
      created_at: '2026-07-14T00:00:05Z',
    }
    render(<RunDisclosure run={{ ...run, status: 'running', finished_at: null }} events={[before, started, yielded, after, edit, completed]} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    const shellRow = screen.getByText('运行 Shell 命令').closest('.tool-execution')!
    const laterNote = screen.getByText('继续编辑说明文件。')
    expect(shellRow.compareDocumentPosition(laterNote) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getAllByText('运行 Shell 命令')).toHaveLength(1)
    expect(shellRow).toHaveTextContent('Shell 命令退出码 0')
    expect(shellRow).toHaveTextContent('完成 · 2 秒')
  })

  it('shows active context compaction outside the collapsed tool details', () => {
    const compaction: RunEvent = {
      id: 4, event_type: 'context_compaction_started', status: 'running', title: '正在压缩上下文',
      detail: '正在更新语义快照。', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:03Z',
    }
    render(<RunDisclosure run={{ ...run, status: 'running', finished_at: null, current_activity: '正在压缩上下文' }} events={[toolEvent, compaction]} progressText="上一阶段" citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText(/正在压缩上下文 · 工具/)).toBeInTheDocument()
    expect(screen.getByText('正在压缩上下文')).toBeInTheDocument()
    expect(screen.getByText('正在更新语义快照。').closest('.context-compaction-event')).not.toBeNull()
    expect(document.querySelector('.run-live-tools')).toBeNull()
  })

  it('shows automatic and explicit Skill activation without exposing metadata', () => {
    const events: RunEvent[] = [
      {
        id: 8, event_type: 'skill_activated', status: 'succeeded', title: 'pdf', detail: '',
        fields: [{ label: '来源', value: 'user' }, { label: '调用方式', value: 'model' }],
        citations: [], tool: null, created_at: '2026-07-14T00:00:03Z',
      },
      {
        id: 9, event_type: 'skill_activated', status: 'succeeded', title: 'playwright', detail: '',
        fields: [{ label: '来源', value: 'user' }, { label: '调用方式', value: 'manual' }],
        citations: [], tool: null, created_at: '2026-07-14T00:00:04Z',
      },
    ]
    render(<RunDisclosure run={run} events={events} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText('Skill · pdf')).toBeInTheDocument()
    expect(screen.getByText('自动加载')).toBeInTheDocument()
    expect(screen.getByText('Skill · playwright')).toBeInTheDocument()
    expect(screen.getByText('显式加载')).toBeInTheDocument()
    expect(screen.queryByText('user')).not.toBeInTheDocument()
  })

  it('uses distinct icons for workspace and web tools', () => {
    const toolEvents: RunEvent[] = [
      { ...toolEvent, id: 5, title: '读取文件', tool: { ...toolEvent.tool!, id: 'read-1', tool_name: 'read_file', display_name: '读取文件' } },
      { ...toolEvent, id: 6, title: '编辑文件', tool: { ...toolEvent.tool!, id: 'edit-1', tool_name: 'edit_file', display_name: '编辑文件' } },
      { ...toolEvent, id: 7, title: '调用 Shell', tool: { ...toolEvent.tool!, id: 'shell-1', tool_name: 'shell', display_name: '调用 Shell' } },
      { ...toolEvent, id: 8, title: '搜索网页', tool: { ...toolEvent.tool!, id: 'search-1', tool_name: 'web_search', display_name: '搜索网页' } },
      { ...toolEvent, id: 9, title: '读取网页', tool: { ...toolEvent.tool!, id: 'fetch-1', tool_name: 'web_fetch', display_name: '读取网页', artifact_available: true, artifact_media_type: 'application/pdf', artifact_byte_count: 2048 } },
    ]
    render(<RunDisclosure run={run} events={toolEvents} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText('读取文件').closest('details')).toHaveClass('tool-kind-read')
    expect(screen.getByText('编辑文件').closest('details')).toHaveClass('tool-kind-edit')
    expect(screen.getByText('调用 Shell').closest('details')).toHaveClass('tool-kind-shell')
    expect(screen.getByText('读取文件').closest('summary')!.querySelector('svg')).toHaveClass('lucide-file-search')
    expect(screen.getByText('编辑文件').closest('summary')!.querySelector('svg')).toHaveClass('lucide-file-pen-line')
    expect(screen.getByText('调用 Shell').closest('summary')!.querySelector('svg')).toHaveClass('lucide-square-terminal')
    expect(screen.getByText('搜索网页').closest('summary')!.querySelector('svg')).toHaveClass('lucide-search')
    expect(screen.getByText('读取网页').closest('summary')!.querySelector('svg')).toHaveClass('lucide-earth')
    fireEvent.click(screen.getByText('读取网页').closest('summary')!)
    expect(screen.getByRole('link', { name: '下载 PDF · 2.0 KB' })).toHaveAttribute('href', '/api/tool-executions/fetch-1/output')
  })

  it('collapses the live process when the run finishes', async () => {
    const running = { ...run, status: 'running' as const, finished_at: null }
    const view = render(<RunDisclosure run={running} events={[toolEvent]} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    const details = view.container.querySelector('.run-disclosure') as HTMLDetailsElement
    expect(details.open).toBe(true)

    view.rerender(<RunDisclosure run={run} events={[toolEvent]} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    await waitFor(() => expect(details.open).toBe(false))
  })

  it('shows the structured failure code in tool details', () => {
    const failed: RunEvent = {
      ...toolEvent,
      status: 'failed',
      detail: '调用偏离目标',
      tool: {
        ...toolEvent.tool!,
        status: 'error',
        error: '调用偏离目标',
        error_code: 'OFF_GOAL_ACTION',
      },
    }
    render(<RunDisclosure run={run} events={[failed]} citationCount={0} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    fireEvent.click(screen.getByText('工具详情').closest('summary')!)
    fireEvent.click(screen.getByText('搜索知识库').closest('summary')!)
    expect(screen.getByText('OFF_GOAL_ACTION')).toBeInTheDocument()
  })
})

describe('MessageCard', () => {
  it('shows only run input and output beside the model label', () => {
    const message: Message = {
      id: 'assistant-1', role: 'assistant', content: '完成。', citations: [], references: [], attachments: [], model_label: 'MiMo 2.5',
    }
    render(<MessageCard message={message} run={{ ...run, workspace_change_count: 0, can_revert: false }} events={[]} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText('完成。')).toBeInTheDocument()
    expect(screen.queryByText('智能助手')).not.toBeInTheDocument()
    expect(screen.getByText('累计输入 100 · 累计输出 20 · MiMo 2.5')).toBeInTheDocument()
    expect(screen.queryByText(/缓存命中/)).not.toBeInTheDocument()
  })

  it('offers the three rollback modes and fork', () => {
    const onRollback = vi.fn()
    const onFork = vi.fn()
    const message: Message = { id: 'assistant-1', role: 'assistant', content: '完成。', citations: [], references: [], attachments: [] }
    render(<MessageCard message={message} run={{ ...run, workspace_change_count: 0, can_revert: false }} events={[]} onRestart={vi.fn()} onLoadEvents={vi.fn()} onRollback={onRollback} onFork={onFork} />)

    fireEvent.click(screen.getByRole('button', { name: '回滚' }))
    fireEvent.click(screen.getByRole('button', { name: '仅会话' }))
    expect(onRollback).toHaveBeenCalledWith('context')
    expect(screen.queryByRole('button', { name: '仅代码' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '从此处 Fork' }))
    expect(onFork).toHaveBeenCalledOnce()
  })

  it('inserts applied guidance between the surrounding tool groups and deduplicates history', () => {
    const message: Message = {
      id: 'assistant-1', role: 'assistant', content: '', citations: [], references: [], attachments: [],
      guidance: [{ id: 8, content: '还要加 transformer', created_at: '2026-07-14T00:00:01Z' }],
    }
    const guidanceEvent: RunEvent = {
      id: 8, event_type: 'guidance_applied', status: 'succeeded', title: '已应用用户引导',
      detail: '还要加 transformer', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z',
    }
    const before = { ...toolEvent, id: 7, tool: { ...toolEvent.tool!, id: 'before', call_id: 'before', display_name: '引导前工具' } }
    const after = { ...toolEvent, id: 9, tool: { ...toolEvent.tool!, id: 'after', call_id: 'after', display_name: '引导后工具' } }
    render(<MessageCard message={message} run={{ ...run, status: 'running', finished_at: null, workspace_change_count: 0, can_revert: false }} events={[before, guidanceEvent, after]} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    const guidance = screen.getByLabelText('用户引导')
    const beforeTool = screen.getByText('引导前工具').closest('.tool-execution')!
    const afterTool = screen.getByText('引导后工具').closest('.tool-execution')!
    expect(guidance).toHaveTextContent('引导还要加 transformer')
    expect(screen.getAllByText('还要加 transformer')).toHaveLength(1)
    expect(screen.queryByText('已应用用户引导')).not.toBeInTheDocument()
    expect(beforeTool.compareDocumentPosition(guidance) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(guidance.compareDocumentPosition(afterTool) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('renders web evidence as a direct safe link', () => {
    const message: Message = {
      id: 'assistant-1',
      role: 'assistant',
      content: '网页结论 [E1]。',
      citations: [{
        index: 1,
        source_type: 'web',
        url: 'https://example.com/report',
        title: 'Report',
        domain: 'example.com',
        content_hash: 'a'.repeat(64),
      }],
      references: [],
      attachments: [],
    }
    render(<MessageCard message={message} events={[]} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    const link = screen.getByRole('link', { name: /example.com · Report/ })
    expect(link).toHaveAttribute('href', 'https://example.com/report')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })
})
