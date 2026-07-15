import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ContextPanel } from '../features/chat/ContextPanel'
import { api } from '../shared/api'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

const preview = {
  mode: 'chat' as const,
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

function Harness({ folderIds }: { folderIds: string[] }) {
  const [open, setOpen] = useState(false)
  return <ContextPanel knowledgeBaseId="kb-1" conversationId="chat-1" profileId="profile-1" thinking="off" mode="chat" folderIds={folderIds} open={open} onOpen={setOpen} refreshVersion={0} active={false} onCompact={vi.fn().mockResolvedValue({ status: 'not_needed', boundary_message_id: null })} codeToolsEnabled={false} />
}

describe('ContextPanel', () => {
  beforeEach(() => {
    vi.mocked(api).mockImplementation((path: string) => Promise.resolve(path.includes('/memory') ? memory : preview) as never)
  })

  it('loads budget without draft polling and fetches memory only when expanded', async () => {
    const view = render(<Harness folderIds={[]} />)
    await waitFor(() => expect(vi.mocked(api)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api).mock.calls[0][0]).toContain('/context-preview')

    view.rerender(<Harness folderIds={['folder-1']} />)
    expect(vi.mocked(api)).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: /上下文已使用/ }))
    expect(await screen.findByText('当前可用输入')).toBeInTheDocument()
    expect(vi.mocked(api).mock.calls.some(([path]) => String(path).includes('/memory'))).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: /记忆详情/ }))
    expect(await screen.findByText('完成上下文改造')).toBeInTheDocument()
    expect(screen.getByText(/消息 message-/)).toBeInTheDocument()
    expect(vi.mocked(api).mock.calls.filter(([path]) => String(path).includes('/memory'))).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: '刷新上下文预算' }))
    await waitFor(() => expect(vi.mocked(api).mock.calls.filter(([path]) => String(path).includes('/context-preview'))).toHaveLength(2))
    expect(String(vi.mocked(api).mock.calls.at(-1)?.[0])).toContain('retrieval_folder_ids=folder-1')
  })
})
