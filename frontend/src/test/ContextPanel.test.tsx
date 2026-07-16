import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ContextPanel } from '../features/chat/ContextPanel'
import { api, previewProjectContext } from '../shared/api'
import type { MemoryCompactResult, RunReference } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn(), previewProjectContext: vi.fn() }))

const preview = {
  mode: 'chat' as const,
  scope: { version: 1, workspace_paths: [], knowledge_bases: [], knowledge_explicit: false, warnings: [] },
  context_window: 128000,
  input_limit: 108000,
  available_tokens: 100000,
  system_tokens: 1200,
  memory_tokens: 800,
  history_tokens: 4000,
  tool_schema_tokens: 1000,
  tool_current_tokens: 0,
  tool_min_tokens: 2000,
  tool_soft_tokens: 32000,
  tool_hard_tokens: 48000,
  output_tokens: 16000,
  safety_tokens: 4000,
}

const memory = {
  version: 2 as const,
  token_count: 120,
  token_limit: 8192,
  boundary_message_id: 'message-1',
  goals: [{ text: '完成上下文改造', source_message_id: 'message-1', source_role: 'user' as const, source_created_at: '2026-07-15T08:00:00Z' }],
  preferences: [], constraints: [], decisions: [], facts: [], entities: [], open_items: [], outcomes: [],
}

function Harness({ references, projectId = 'project-1', profileId = 'profile-1', onCompact = vi.fn().mockResolvedValue({ status: 'not_needed', boundary_message_id: null }) }: { references: RunReference[]; projectId?: string; profileId?: string; onCompact?: () => Promise<MemoryCompactResult> }) {
  const [open, setOpen] = useState(false)
  return <ContextPanel projectId={projectId} conversationId="chat-1" profileId={profileId} thinking="off" mode="chat" references={references} open={open} onOpen={setOpen} refreshVersion={0} active={false} onCompact={onCompact} />
}

describe('ContextPanel', () => {
  beforeEach(() => {
    vi.mocked(api).mockReset()
    vi.mocked(previewProjectContext).mockReset()
    vi.mocked(api).mockImplementation((path: string) => Promise.resolve(path.includes('/memory') ? memory : preview) as never)
    vi.mocked(previewProjectContext).mockResolvedValue(preview)
  })

  it('loads budget without draft polling and fetches memory only when expanded', async () => {
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(previewProjectContext).mock.calls[0][0]).toBe('project-1')

    const reference: RunReference = { kind: 'knowledge_folder', knowledge_base_id: 'kb-1', folder_id: 'folder-1' }
    view.rerender(<Harness references={[reference]} />)
    expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: /上下文已使用/ }))
    expect(await screen.findByText('当前可用输入')).toBeInTheDocument()
    expect(vi.mocked(api)).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /记忆详情/ }))
    expect(await screen.findByText('完成上下文改造')).toBeInTheDocument()
    expect(screen.getByText(/消息 message-/)).toBeInTheDocument()
    expect(vi.mocked(api).mock.calls.filter(([path]) => String(path).includes('/memory'))).toHaveLength(1)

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
    let resolvePreview!: (value: typeof preview) => void
    vi.mocked(previewProjectContext).mockReturnValueOnce(new Promise((resolve) => { resolvePreview = resolve }))
    const view = render(<Harness references={[]} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: /上下文已使用/ }))

    view.rerender(<Harness references={[]} profileId="" />)
    await act(async () => { resolvePreview(preview); await Promise.resolve() })

    expect(screen.queryByText('100K')).not.toBeInTheDocument()
    expect(screen.getByTitle('请先选择模型')).toBeDisabled()
  })

  it('keeps a preview refresh failure visible after memory refresh succeeds', async () => {
    render(<Harness references={[]} onCompact={vi.fn().mockResolvedValue({ status: 'refreshed', boundary_message_id: null })} />)
    await waitFor(() => expect(vi.mocked(previewProjectContext)).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: /上下文已使用/ }))
    fireEvent.click(screen.getByRole('button', { name: /记忆详情/ }))
    expect(await screen.findByText('完成上下文改造')).toBeInTheDocument()
    vi.mocked(previewProjectContext).mockRejectedValueOnce(new Error('预算服务不可用'))

    fireEvent.click(screen.getByRole('button', { name: '立即更新记忆' }))

    expect(await screen.findByText('记忆已更新，但上下文显示刷新失败：预算服务不可用')).toBeInTheDocument()
    expect(screen.getByText('已刷新记忆')).toBeInTheDocument()
  })
})
