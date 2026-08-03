import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ContextPanel } from '../features/chat/ContextPanel'
import { previewProjectContext } from '../shared/api'
import type { ContextBudget, ConversationRun, RunReference } from '../shared/types'

vi.mock('../shared/api', () => ({ previewProjectContext: vi.fn() }))

const preview: ContextBudget = {
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
  context_window: 128000,
  input_limit: 108000,
  used_tokens: 5100,
  model_visible_tokens: 5100,
  remaining_tokens: 102900,
  active_run_id: null,
  generation_id: 'generation-2',
  context_epoch: 0,
  compaction_trigger_tokens: 88000,
  compaction_target_tokens: 32400,
  compaction_trigger_ratio: 81.48,
  compaction_target_ratio: 30,
  system_tokens: 1200,
  semantic_tokens: 300,
  dialogue_tokens: 1000,
  historical_tool_context_tokens: 1400,
  tool_schema_tokens: 700,
  skill_catalog_tokens: 500,
  active_skill_tokens: 0,
  active_tool_context_tokens: 0,
  tool_min_tokens: 10000,
  output_tokens: 16000,
  safety_tokens: 4000,
  generation: 2,
  total_input_tokens: 10000,
  total_cached_input_tokens: 7500,
  agent_input_tokens: 8000,
  agent_cached_input_tokens: 7600,
}

const activeRun: ConversationRun = {
  id: 'run-1', conversation_id: 'chat-1', user_message_id: 'user-1', assistant_message_id: 'assistant-1',
  retry_of_run_id: null, workspace_change_count: 0, can_revert: false, reverted_at: null,
  status: 'running', stage: 'tools', generation_id: 'generation-2',
  initial_generation_id: 'generation-1', context_epoch: 1, context_used_tokens: 8100,
  model_profile_id: 'profile-1', thinking_effort: 'off',
  permission_mode: 'auto',
  agent_mode: 'default',
  scope: preview.scope, workspace_root: 'D:\\provenact', max_tool_calls: 64, tool_calls_used: 2,
  tool_execution_count: 2, current_activity: '正在读取文件', input_tokens: 0, output_tokens: 0,
  reasoning_tokens: 0, cached_input_tokens: 0, model_calls: 1, peak_input_tokens: 0,
  active_skill: { name: 'review', version: '1', source: 'project', sha256: 'a'.repeat(64), invocation: 'manual' },
  tool_schema_tokens: 700, tool_schema_hash: 'b'.repeat(64),
  tool_protocol_version: 4,
  skill_catalog_tokens: 0, active_skill_tokens: 900, context_tail_tokens: 2500,
  error: null, pending_approvals: [], created_at: '2026-07-14T00:00:00Z',
  updated_at: '2026-07-14T00:00:01Z', started_at: '2026-07-14T00:00:00Z', finished_at: null,
}

function Harness({ references, projectId = 'project-1', profileId = 'profile-1', run }: {
  references: RunReference[]
  projectId?: string
  profileId?: string
  run?: ConversationRun
}) {
  const [open, setOpen] = useState(false)
  return <ContextPanel projectId={projectId} conversationId="chat-1" profileId={profileId} references={references} open={open} onOpen={setOpen} refreshVersion={0} activeRun={run} />
}

describe('ContextPanel', () => {
  beforeEach(() => {
    vi.mocked(previewProjectContext).mockReset()
    vi.mocked(previewProjectContext).mockResolvedValue(preview)
  })

  it('shows true remaining tokens and keeps mutually exclusive details collapsed', async () => {
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    const reference: RunReference = { kind: 'knowledge_folder', knowledge_base_id: 'kb-1', folder_id: 'folder-1' }
    view.rerender(<Harness references={[reference]} />)
    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))

    expect(await screen.findByRole('dialog', { name: '上下文预算' })).toHaveTextContent('103K 剩余')
    expect(screen.getByRole('button', { name: '查看上下文' }).querySelector('.context-ring-value')).toHaveStyle({ strokeDashoffset: 95 })
    expect(screen.getByText('固定指令与 Skill')).toBeInTheDocument()
    expect(screen.getByText('会话上下文')).toBeInTheDocument()
    expect(screen.getByText('工具上下文')).toBeInTheDocument()
    expect(screen.getByText('系统指令')).not.toBeVisible()
    fireEvent.click(screen.getByText('详情'))
    expect(screen.getByText('系统指令')).toBeVisible()
    expect(screen.getByText('模型输出上限').closest('.context-budget-row')).toHaveTextContent('16K')
    expect(screen.getByText('工具启动最低余量').closest('.context-budget-row')).toHaveTextContent('10K')
    expect(screen.getByText('当前模型输入').closest('.context-budget-row')).toHaveTextContent('5.1K')
    expect(screen.getByText('L3 触发线（剩余 20K）').closest('.context-budget-row')).toHaveTextContent('88K')
    expect(screen.getByText('L3 回落硬上限').closest('.context-budget-row')).toHaveTextContent('32K')
    expect(screen.getByText('Context Epoch').closest('.context-budget-row')).toHaveTextContent('0')
    expect(screen.getByText('Skill 目录')).toBeInTheDocument()
    expect(screen.queryByText('Session Memory')).not.toBeInTheDocument()
    expect(screen.getByText('主 Agent 缓存命中率')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '刷新上下文预算' }))

    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(previewProjectContext).mock.calls.at(-1)?.[1].references).toEqual([reference])
  })

  it('updates Skill and tool usage from run snapshots without another preview request', async () => {
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    view.rerender(<Harness references={[]} run={activeRun} />)
    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))

    expect(screen.getByText('8.1K 已用')).toBeInTheDocument()
    expect(screen.getByText('100K 剩余')).toBeInTheDocument()
    expect(screen.getByText('Skill 目录').closest('.context-budget-row')).toHaveTextContent('0')
    expect(screen.getByText('显式 Skill').closest('.context-budget-row')).toHaveTextContent('900')
    expect(screen.getByText('Context Epoch').closest('.context-budget-row')).toHaveTextContent('1')
    expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1)
  })

  it('shows only a neutral status while compaction is active', async () => {
    render(<Harness references={[]} run={{ ...activeRun, current_activity: '正在压缩上下文' }} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))

    const dialog = screen.getByRole('dialog', { name: '上下文预算' })
    expect(dialog).toHaveTextContent('正在压缩上下文')
    expect(dialog).not.toHaveTextContent('固定指令与 Skill')
  })

  it('uses the current reference snapshot when the project changes', async () => {
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    const reference: RunReference = { kind: 'workspace_path', path: 'src' }
    view.rerender(<Harness projectId="project-2" references={[reference]} />)

    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(previewProjectContext).mock.calls.at(-1)).toEqual([
      'project-2',
      expect.objectContaining({ references: [reference] }),
    ])
  })

  it('invalidates an in-flight preview when the model profile is cleared', async () => {
    let resolvePreview!: (value: ContextBudget) => void
    vi.mocked(previewProjectContext).mockReturnValueOnce(new Promise((resolve) => { resolvePreview = resolve }))
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))
    view.rerender(<Harness references={[]} profileId="" />)
    await act(async () => { resolvePreview(preview); await Promise.resolve() })

    expect(screen.queryByText('102K')).not.toBeInTheDocument()
    expect(screen.getByTitle('请先选择模型')).toBeDisabled()
  })

  it('keeps a preview refresh failure visible', async () => {
    render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))
    vi.mocked(previewProjectContext).mockRejectedValueOnce(new Error('预算服务不可用'))
    fireEvent.click(screen.getByRole('button', { name: '刷新上下文预算' }))

    expect(await screen.findByText('预算服务不可用')).toBeInTheDocument()
  })
})
