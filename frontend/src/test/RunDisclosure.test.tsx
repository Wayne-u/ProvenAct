import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ApprovalPopover } from '../features/chat/ApprovalPopover'
import { MessageCard } from '../features/chat/MessageCard'
import { RunDisclosure } from '../features/chat/RunDisclosure'
import type { ConversationRun, Message, RunEvent } from '../shared/types'

const run: ConversationRun = {
  id: 'run-1', conversation_id: 'conversation-1', user_message_id: 'user-1', assistant_message_id: 'assistant-1',
  retry_of_run_id: null,
  workspace_change_count: 0, can_revert: false, reverted_at: null,
  mode: 'deep_research', status: 'succeeded', stage: 'done', model_profile_id: 'profile-1', thinking_effort: 'high',
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] }, workspace_root: 'D:\\my-rag', max_parallel_agents: 3, max_tool_calls: 32, tool_calls_used: 1, current_activity: '完成',
  report_summary: '摘要', has_evidence_gaps: false, input_tokens: 10, output_tokens: 20, reasoning_tokens: 5,
  cached_input_tokens: 4, model_calls: 2, peak_input_tokens: 7,
  error: null, active_agent_count: 0, pending_approvals: [], created_at: '2026-07-14T00:00:00Z', updated_at: '2026-07-14T00:00:02Z',
  started_at: '2026-07-14T00:00:00Z', finished_at: '2026-07-14T00:00:02Z',
  steps: [{ id: 'step-1', key: 'step_1', title: '查找证据', position: 0, depends_on: [], acceptance_criteria: '至少一条证据', status: 'completed', supplemental: false, evidence_count: 1, current_activity: '完成', result_summary: '', termination_reason: '达到步骤知识工具预算', review_summary: '通过', missing_evidence: [] }],
}

const events: RunEvent[] = [{
  id: 1, event_type: 'tool_finished', status: 'succeeded', title: '搜索知识库', detail: '找到 1 条证据', step_id: 'step-1', fields: [], citations: [], created_at: '2026-07-14T00:00:01Z',
  tool: { id: 'tool-1', call_id: 'call-1', tool_name: 'search_knowledge_base', display_name: '搜索知识库', status: 'succeeded', summary: '找到 1 条证据', elapsed_ms: 800, parameters: [{ label: '检索词', value: 'TPSN 动态场景' }], results: [{ label: '命中', value: ['论文 A', '论文 B'] }], citations: [], error: null },
}]

describe('RunDisclosure', () => {
  it('offers one-click source revert for a terminal run with changes', () => {
    const onRevert = vi.fn()
    render(
      <RunDisclosure
        run={{ ...run, workspace_change_count: 3, can_revert: true }}
        events={[]}
        citationCount={0}
        onCancel={vi.fn()}
        onRestart={vi.fn()}
        onRevert={onRevert}
        onLoadEvents={vi.fn()}
      />,
    )

    expect(screen.getByText(/3 个工作区文件变化/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '回退本次源码改动' }))
    expect(onRevert).toHaveBeenCalledOnce()
  })

  it('shows approval above the composer and submits the decision', () => {
    const onApproval = vi.fn().mockResolvedValue(undefined)
    const onResetGrants = vi.fn().mockResolvedValue(undefined)
    const approvalRun: ConversationRun = {
      ...run,
      mode: 'chat',
      status: 'awaiting_approval',
      pending_approvals: [{
        id: 'approval-1',
        call_id: 'call-1',
        tool_name: 'shell',
        status: 'pending',
        decision: '',
        reason: '命令需要用户批准',
        risk_types: ['network', 'outside_workspace'],
        targets: ['C:/outside'],
        command: 'custom-tool --send',
        cwd: '.',
        permission_requests: [{ permission: 'shell', reason: '需要批准', patterns: ['custom-tool --send'], always_patterns: ['custom-tool *'], risk_types: ['network'], targets: [], details: {} }],
        plan_hash: 'plan', policy_hash: 'policy', can_grant_conversation: true,
      }],
    }
    render(<ApprovalPopover approvals={approvalRun.pending_approvals} onDecision={onApproval} onResetGrants={onResetGrants} />)

    expect(screen.getByText('custom-tool --send')).toBeInTheDocument()
    expect(screen.getByText('联网、工作区外路径')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '仅本次' }))
    expect(onApproval).toHaveBeenCalledWith('approval-1', 'once')
    fireEvent.click(screen.getByRole('button', { name: '清除本聊天工具授权' }))
    expect(onResetGrants).toHaveBeenCalledOnce()

    fireEvent.click(screen.getByRole('button', { name: /待批准调用 1/ }))
    expect(screen.queryByRole('dialog', { name: '工具调用审批' })).not.toBeInTheDocument()
  })

  it('keeps a failed approval retryable and displays the error in the card', async () => {
    const approvalRun: ConversationRun = {
      ...run,
      mode: 'chat',
      status: 'awaiting_approval',
      pending_approvals: [{
        id: 'approval-1', call_id: 'call-1', tool_name: 'shell', status: 'pending', decision: '',
        reason: '命令需要用户批准', risk_types: ['network'], targets: [], command: 'tool', cwd: '.',
        permission_requests: [{ permission: 'shell', reason: '需要批准', patterns: ['tool'], always_patterns: ['tool *'], risk_types: ['network'], targets: [], details: {} }],
        plan_hash: 'plan', policy_hash: 'policy', can_grant_conversation: true,
      }],
    }
    render(<ApprovalPopover approvals={approvalRun.pending_approvals} onDecision={vi.fn().mockRejectedValue(new Error('审批状态已变化'))} onResetGrants={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: '仅本次' }))

    expect(await screen.findByText('提交审批失败：审批状态已变化')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '仅本次' })).toBeEnabled())
  })

  it('locks approval decisions and cancellation behind the same run action', () => {
    const approvalRun: ConversationRun = {
      ...run,
      mode: 'chat',
      status: 'awaiting_approval',
      pending_approvals: [{
        id: 'approval-1', call_id: 'call-1', tool_name: 'shell', status: 'pending', decision: '',
        reason: '命令需要用户批准', risk_types: ['network'], targets: [], command: 'tool', cwd: '.',
        permission_requests: [{ permission: 'shell', reason: '需要批准', patterns: ['tool'], always_patterns: ['tool *'], risk_types: ['network'], targets: [], details: {} }],
        plan_hash: 'plan', policy_hash: 'policy', can_grant_conversation: true,
      }],
    }
    render(<>
      <ApprovalPopover approvals={approvalRun.pending_approvals} disabled onDecision={vi.fn()} onResetGrants={vi.fn()} />
      <RunDisclosure run={approvalRun} events={[]} citationCount={0} actionBusy onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />
    </>)

    expect(screen.getByRole('button', { name: '仅本次' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '拒绝' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /待批准调用 1/ }))
    fireEvent.click(screen.getByText(/等待批准/))
    expect(screen.queryByText('tool')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消回答' })).toBeDisabled()
  })

  it('renders external code-tool approval without shell-only fields', () => {
    const approval = {
      id: 'approval-read', call_id: 'call-read', tool_name: 'read_file', status: 'pending', decision: '',
      reason: '本次调用将读取项目工作区之外的路径', risk_types: ['outside_workspace'],
      targets: ['C:/outside/module.py'], command: '', cwd: '',
      permission_requests: [{
        permission: 'external_directory_read', reason: '需要批准', patterns: ['C:/outside/module.py'],
        always_patterns: ['C:/outside/module.py'], risk_types: ['outside_workspace'],
        targets: ['C:/outside/module.py'], details: { write: false },
      }],
      plan_hash: '', policy_hash: 'policy', can_grant_conversation: true,
    }

    render(<ApprovalPopover approvals={[approval]} onDecision={vi.fn()} onResetGrants={vi.fn()} />)

    expect(screen.getByText('工具需要批准')).toBeInTheDocument()
    expect(screen.getByText('读取外部路径')).toBeInTheDocument()
    expect(screen.queryByText('命令')).not.toBeInTheDocument()
    expect(screen.queryByText('cwd')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '当前聊天始终允许' })).toBeEnabled()
  })

  it('shows default-scope warnings once in the run disclosure', () => {
    const warning = '知识库“旧资料”当前不可检索，本轮已跳过'
    render(<RunDisclosure run={{ ...run, scope: { ...run.scope, warnings: [warning] } }} events={[]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    fireEvent.click(screen.getByText(/范围警告 1/))
    expect(screen.getAllByText(warning)).toHaveLength(1)
  })

  it('renders code citations as relative paths without document links', () => {
    const codeMessage: Message = {
      role: 'assistant',
      content: '代码结论 [1]',
      references: [],
      citations: [{
        index: 1,
        source_type: 'code',
        workspace_id: 'workspace-1',
        path: 'src/service.py',
        start_line: 4,
        end_line: 6,
        locator: 'L4-L6',
        content_hash: 'abc123',
      }],
    }
    const { container } = render(<MessageCard message={codeMessage} events={[]} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText(/src\/service.py · L4-L6/)).toBeInTheDocument()
    expect(container.querySelector('.citation-chips a')).toBeNull()
  })

  it('renders persisted knowledge reference labels without the current mount list', () => {
    const message: Message = {
      role: 'user',
      content: '比较两种方法',
      citations: [],
      references: [
        {
          kind: 'knowledge_folder',
          knowledge_base_id: 'kb-removed',
          knowledge_base_name: '历史方法库',
          folder_id: 'folder-removed',
          folder_path: '实验/变工况',
          source_deleted: true,
          folder_deleted: true,
        },
      ],
    }

    render(<MessageCard message={message} events={[]} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText('@知识库/历史方法库/实验/变工况（来源已删除）')).toBeInTheDocument()
  })

  it('renders readable nested tool details without raw JSON', () => {
    render(<RunDisclosure run={run} events={events} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    expect(document.querySelector('.tool-execution > summary')).toHaveTextContent('找到 1 条证据')
    fireEvent.click(screen.getByText(/研究完成/))
    expect(document.querySelector('.run-metrics')).toBeNull()
    fireEvent.click(screen.getByText('查找证据'))
    fireEvent.click(screen.getByText('搜索知识库'))
    expect(screen.getByText('达到步骤知识工具预算')).toBeInTheDocument()
    expect(screen.getByText('TPSN 动态场景')).toBeInTheDocument()
    expect(screen.getByText('论文 A')).toBeInTheDocument()
    expect(document.querySelector('pre')).toBeNull()
    expect(document.body.textContent).not.toContain('{"')
  })

  it('hides chat lifecycle noise and keeps tool executions', () => {
    const chatRun = { ...run, mode: 'chat' as const }
    const lifecycle: RunEvent[] = [
      { id: 2, event_type: 'accepted', status: 'queued', title: '运行已创建', detail: '', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:00Z' },
      { id: 3, event_type: 'answer', status: 'succeeded', title: '回答已生成', detail: '', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:02Z' },
      { ...events[0], id: 4, step_id: null },
    ]
    render(<RunDisclosure run={chatRun} events={lifecycle} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    fireEvent.click(screen.getByText(/调用 1 个工具/))
    expect(screen.getByText('搜索知识库')).toBeInTheDocument()
    expect(screen.queryByText('运行已创建')).not.toBeInTheDocument()
    expect(screen.queryByText('回答已生成')).not.toBeInTheDocument()
  })

  it('shows the research result once at step level and hides duplicate lifecycle events', () => {
    const lifecycle: RunEvent[] = [
      { id: 2, event_type: 'research_step', status: 'succeeded', title: '查找证据 已提交评审', detail: '## 旧的重复结论', step_id: 'step-1', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z' },
      { id: 3, event_type: 'review', status: 'succeeded', title: '查找证据 评审完成', detail: '通过', step_id: 'step-1', fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:02Z' },
    ]
    render(
      <RunDisclosure
        run={{ ...run, steps: [{ ...run.steps[0], result_summary: '## 性能结论\n\n**TPSN** 误差更低。' }] }}
        events={lifecycle}
        citationCount={1}
        onCancel={vi.fn()}
        onRestart={vi.fn()}
        onLoadEvents={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByText(/研究完成/))
    fireEvent.click(screen.getByText('查找证据'))

    expect(screen.getByRole('heading', { name: '性能结论' })).toBeInTheDocument()
    expect(screen.getByText('TPSN')).toBeInTheDocument()
    expect(screen.queryByText('查找证据 已提交评审')).not.toBeInTheDocument()
    expect(screen.queryByText('查找证据 评审完成')).not.toBeInTheDocument()
  })

  it('groups evidence chunks that point to the same document page', () => {
    const citationEvent: RunEvent = {
      ...events[0],
      tool: {
        ...events[0].tool!,
        citations: [
          { document_id: 'doc-1', document_name: '论文.pdf', chunk_id: 'chunk-1', page: 7 },
          { document_id: 'doc-1', document_name: '论文.pdf', chunk_id: 'chunk-2', page: 7 },
        ],
      },
    }
    const { container } = render(
      <RunDisclosure run={run} events={[citationEvent]} citationCount={2} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />,
    )

    fireEvent.click(screen.getByText(/研究完成/))
    fireEvent.click(screen.getByText('查找证据'))
    fireEvent.click(screen.getByText('搜索知识库'))

    expect(screen.getByText(/第 7 页 · 2 个片段/)).toBeInTheDocument()
    expect(container.querySelectorAll('.tool-citations a')).toHaveLength(1)
  })

  it('keeps an expanded tool row stable when its live event finishes', () => {
    const runningEvent: RunEvent = {
      ...events[0],
      event_type: 'tool_started',
      tool: { ...events[0].tool!, status: 'running', summary: '', elapsed_ms: 0 },
    }
    const view = render(
      <RunDisclosure run={run} events={[runningEvent]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />,
    )

    fireEvent.click(screen.getByText(/研究完成/))
    fireEvent.click(screen.getByText('查找证据'))
    fireEvent.click(screen.getByText('搜索知识库'))
    const runningRow = view.container.querySelector('.tool-execution')
    expect(runningRow).toHaveAttribute('open')

    view.rerender(
      <RunDisclosure run={run} events={[{ ...events[0], id: 2 }]} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />,
    )

    const finishedRow = view.container.querySelector('.tool-execution')
    expect(finishedRow).toBe(runningRow)
    expect(finishedRow).toHaveAttribute('open')
  })

  it('shows the latest live output for a running tool', () => {
    const progressEvent: RunEvent = {
      ...events[0],
      event_type: 'tool_progress',
      detail: '程序输出：你好',
      tool: { ...events[0].tool!, status: 'running', summary: '', elapsed_ms: 0 },
    }
    render(
      <RunDisclosure run={run} events={[progressEvent]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />,
    )

    fireEvent.click(screen.getByText(/研究完成/))
    fireEvent.click(screen.getByText('查找证据'))
    fireEvent.click(screen.getByText('搜索知识库'))

    expect(screen.getByText('程序输出：你好')).toBeInTheDocument()
  })

  it('keeps parallel progress in the research header only', () => {
    const parallelEvent: RunEvent = {
      id: 5, event_type: 'stage', status: 'running', title: '并行执行 3 个 Agent 动作', detail: '', step_id: null,
      fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z',
    }
    render(<RunDisclosure run={{ ...run, status: 'running', active_agent_count: 3 }} events={[parallelEvent]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    expect(screen.getByText(/并行 3\/3/)).toBeInTheDocument()
    expect(screen.queryByText('并行执行 3 个 Agent 动作')).not.toBeInTheDocument()
  })

  it('shows step dependencies without nesting them', () => {
    const dependentRun = {
      ...run,
      steps: [
        run.steps[0],
        { ...run.steps[0], id: 'step-2', key: 'step_2', title: '综合流程', position: 1, depends_on: ['step_1'] },
      ],
    }
    render(<RunDisclosure run={dependentRun} events={[]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)
    expect(screen.getByText(/依赖步骤 1/)).toBeInTheDocument()
  })

  it('shows a concrete supplemental task with its original step association', () => {
    const supplementalRun = {
      ...run,
      steps: [
        run.steps[0],
        {
          ...run.steps[0],
          id: 'supplement-1',
          key: 'supplement_1',
          title: '补充实际应用条件的直接证据',
          position: 1,
          depends_on: ['step_1'],
          supplemental: true,
        },
      ],
    }
    render(<RunDisclosure run={supplementalRun} events={[]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    expect(screen.getByText('补充实际应用条件的直接证据 · 补证')).toBeInTheDocument()
    expect(screen.getByText(/依赖步骤 1/)).toBeInTheDocument()
    expect(screen.queryByText(/补证：step_/)).not.toBeInTheDocument()
  })

  it('collapses research reports to a preview together with citations', () => {
    const message: Message = {
      role: 'assistant',
      content: '# 综合报告\n\n第一段。\n\n第二段。\n\n第三段。\n\n第四段。\n\n第五段。\n\n第六段。\n\n## 引用清单\n\n[1] 文档 A',
      references: [],
      citations: [{ index: 1, chunk_id: 'chunk-1', document_id: 'document-1', document_name: '文档 A', section: null, page: 3, locator: null, excerpt: '证据', score: 1 }],
    }
    const { container } = render(
      <MessageCard
        message={message}
        run={run}
        events={[]}
        onCancel={vi.fn()}
        onRestart={vi.fn()}
        onLoadEvents={vi.fn()}
      />,
    )
    const toggle = screen.getByRole('button', { name: '展开完整报告' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(container.querySelector('.report-content')).toHaveClass('collapsed')
    expect(screen.queryByText(/文档 A/)).not.toBeInTheDocument()

    fireEvent.click(toggle)
    expect(screen.getByRole('button', { name: '收起完整报告' })).toHaveAttribute('aria-expanded', 'true')
    expect(container.querySelector('.report-content')).not.toHaveClass('collapsed')
    expect(screen.getByText(/文档 A/)).toBeInTheDocument()
  })

  it('renders intermediate model notes between tool rows in chat mode', () => {
    const chatRun = { ...run, mode: 'chat' as const }
    const noteEvent: RunEvent = {
      id: 6, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '先建立基线，**再逐阶段**修复。', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z',
    }
    render(<RunDisclosure run={chatRun} events={[noteEvent, { ...events[0], id: 7, step_id: null }]} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    fireEvent.click(screen.getByText(/调用 1 个工具/))
    const note = document.querySelector('.run-note')
    expect(note).toHaveTextContent('先建立基线')
    expect(note?.querySelector('strong')).toHaveTextContent('再逐阶段')
    expect(screen.getByText('搜索知识库')).toBeInTheDocument()
  })

  it('hides legacy synthetic notes for empty model output', () => {
    const chatRun = { ...run, mode: 'chat' as const }
    const noteEvent: RunEvent = {
      id: 6, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '模型本轮未返回可见说明；将按顺序执行：读取文件。', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:01Z',
    }
    render(<RunDisclosure run={chatRun} events={[noteEvent, { ...events[0], id: 7, step_id: null }]} citationCount={1} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    fireEvent.click(screen.getByText(/调用 1 个工具/))
    expect(screen.queryByText(/模型本轮未返回可见说明/)).not.toBeInTheDocument()
    expect(screen.getByText('搜索知识库')).toBeInTheDocument()
  })

  it('keeps every tool call as its own row in chronological order without grouping', () => {
    const chatRun = { ...run, mode: 'chat' as const, tool_calls_used: 2 }
    const editTool = (id: number, summary: string): RunEvent => ({
      ...events[0],
      id,
      step_id: null,
      tool: { ...events[0].tool!, id: `tool-${id}`, call_id: `tool-${id}`, display_name: '编辑文件', summary },
    })
    const noteEvent: RunEvent = {
      id: 12, event_type: 'assistant_note', status: 'succeeded', title: '过程说明', detail: '继续下一步。', step_id: null, fields: [], citations: [], tool: null, created_at: '2026-07-14T00:00:02Z',
    }
    const { container } = render(<RunDisclosure run={chatRun} events={[editTool(10, 'a.py +1 -0'), noteEvent, editTool(11, 'b.py +2 -1')]} citationCount={0} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    fireEvent.click(screen.getByText(/调用 2 个工具/))
    expect(container.querySelector('.tool-group')).toBeNull()
    const rows = [...container.querySelectorAll('.tool-execution, .run-note')]
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent('a.py +1 -0')
    expect(rows[1]).toHaveTextContent('继续下一步。')
    expect(rows[2]).toHaveTextContent('b.py +2 -1')
  })

  it('shows run metrics next to the model label below the answer', () => {
    const message: Message = { role: 'assistant', content: '回答。', citations: [], references: [], model_label: 'OpenCode Go · test-model' }
    render(<MessageCard message={message} run={{ ...run, mode: 'chat' }} events={[]} onCancel={vi.fn()} onRestart={vi.fn()} onLoadEvents={vi.fn()} />)

    const footer = document.querySelector('.message-model')
    expect(footer).toHaveTextContent('总输入 10')
    expect(footer).toHaveTextContent('缓存命中 4·40%')
    expect(footer).toHaveTextContent('单次输入峰值 7')
    expect(footer).toHaveTextContent('模型调用 2')
    expect(footer).toHaveTextContent('OpenCode Go · test-model')
    expect(footer?.textContent?.indexOf('模型调用 2')).toBeLessThan(footer?.textContent?.indexOf('OpenCode Go') ?? 0)
    expect(document.querySelector('.run-metrics')).toBeNull()
  })

  it('places the execution disclosure before the final answer', () => {
    const message: Message = { role: 'assistant', content: '这是最终回答。', citations: [], references: [] }
    const { container } = render(
      <MessageCard
        message={message}
        run={{ ...run, mode: 'chat' }}
        events={[]}
        onCancel={vi.fn()}
        onRestart={vi.fn()}
        onLoadEvents={vi.fn()}
      />,
    )
    const answer = screen.getByText('这是最终回答。')
    const disclosure = container.querySelector('.run-disclosure')
    expect(disclosure!.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
