import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ContextPanel } from '../features/chat/ContextPanel'
import { previewProjectContext } from '../shared/api'
import type { ContextBudget, RunReference } from '../shared/types'

vi.mock('../shared/api', () => ({ previewProjectContext: vi.fn() }))

const preview: ContextBudget = {
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
  context_window: 128000,
  input_limit: 108000,
  used_tokens: 6000,
  available_tokens: 100000,
  system_tokens: 1200,
  semantic_tokens: 800,
  conversation_context_tokens: 4000,
  dialogue_tokens: 1000,
  session_memory_tokens: 1200,
  historical_tool_context_tokens: 1800,
  tool_schema_tokens: 1000,
  active_tool_context_tokens: 0,
  tool_min_tokens: 2000,
  output_tokens: 16000,
  safety_tokens: 4000,
  total_input_tokens: 10000,
  total_cached_input_tokens: 7500,
  agent_input_tokens: 8000,
  agent_cached_input_tokens: 7600,
}

function Harness({ references, projectId = 'project-1', profileId = 'profile-1' }: { references: RunReference[]; projectId?: string; profileId?: string }) {
  const [open, setOpen] = useState(false)
  return <ContextPanel projectId={projectId} conversationId="chat-1" profileId={profileId} thinking="off" references={references} open={open} onOpen={setOpen} refreshVersion={0} active={false} />
}

describe('ContextPanel', () => {
  beforeEach(() => {
    vi.mocked(previewProjectContext).mockReset()
    vi.mocked(previewProjectContext).mockResolvedValue(preview)
  })

  it('loads the budget and refreshes with the latest reference snapshot', async () => {
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    const reference: RunReference = { kind: 'knowledge_folder', knowledge_base_id: 'kb-1', folder_id: 'folder-1' }
    view.rerender(<Harness references={[reference]} />)
    expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: '查看上下文' }))
    expect(await screen.findByRole('dialog', { name: '上下文预算' })).toHaveTextContent('100K 剩余')
    expect(screen.getByRole('button', { name: '查看上下文' }).querySelector('.context-ring-value')).toHaveStyle({ strokeDashoffset: 94 })
    expect(screen.queryByRole('button', { name: '详情' })).not.toBeInTheDocument()
    expect(screen.getByText('运行记忆')).toBeInTheDocument()
    expect(screen.getByText('跨轮压缩状态')).toBeInTheDocument()
    expect(screen.getByText('最近工具记录')).toBeInTheDocument()
    expect(screen.getByText('用户与回答')).toBeInTheDocument()
    expect(screen.getByText('当前工具过程')).toBeInTheDocument()
    expect(screen.getByText('主 Agent 缓存命中率')).toBeInTheDocument()
    expect(screen.getByText('95%')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '刷新上下文预算' }))

    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(previewProjectContext).mock.calls.at(-1)?.[1].references).toEqual([reference])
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

    expect(screen.queryByText('100K')).not.toBeInTheDocument()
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
