import { act, renderHook, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useConversationSettings } from '../features/chat/useConversationSettings'
import { api } from '../shared/api'
import type { Conversation, ModelProfile } from '../shared/types'

vi.mock('../shared/api', () => ({ api: vi.fn() }))

const profile: ModelProfile = {
  id: 'profile-1', name: 'Model', kind: 'chat', provider: 'openai',
  base_url: 'https://api.example.com', model: 'model-1', dimensions: null,
  context_window: 128000, max_output_tokens: 16000, is_enabled: true, is_default: true,
  supports_vision: true, has_api_key: true, is_local: false, created_at: '2026-08-02T00:00:00Z',
}
const conversation: Conversation = {
  id: 'conversation-1', project_id: 'project-1', title: 'test', chat_profile_id: profile.id,
  thinking_enabled: false, thinking_effort: 'medium', permission_mode: 'auto', agent_mode: 'default',
  archived_at: null, created_at: '2026-08-02T00:00:00Z', updated_at: '2026-08-02T00:00:00Z',
}
const profiles = [profile]

describe('useConversationSettings', () => {
  beforeEach(() => vi.mocked(api).mockReset())

  it('rolls rapid consecutive failures back to the last server-confirmed value', async () => {
    let rejectFirst!: (error: Error) => void
    let rejectSecond!: (error: Error) => void
    vi.mocked(api)
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectFirst = reject }))
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectSecond = reject }))
    const { result } = renderHook(() => {
      const [feedback, setFeedback] = useState('')
      return { feedback, settings: useConversationSettings(conversation, profiles, setFeedback) }
    })
    let first!: Promise<void>
    let second!: Promise<void>
    act(() => {
      first = result.current.settings.changePermissionMode('full_access')
      second = result.current.settings.changePermissionMode('ask')
    })
    expect(result.current.settings.permissionMode).toBe('ask')

    await waitFor(() => expect(api).toHaveBeenCalledOnce())
    await act(async () => { rejectFirst(new Error('save failed')); await first })
    await waitFor(() => expect(api).toHaveBeenCalledTimes(2))
    await act(async () => { rejectSecond(new Error('save failed')); await second })

    await waitFor(() => expect(result.current.settings.permissionMode).toBe('auto'))
    expect(result.current.feedback).toContain('更新权限模式失败')
  })

  it('does not overwrite an optimistic selection with a stale conversation refresh', async () => {
    vi.mocked(api).mockResolvedValue({} as never)
    const { result, rerender } = renderHook(({ value }: { value: Conversation }) => {
      const [feedback, setFeedback] = useState('')
      return { feedback, settings: useConversationSettings(value, profiles, setFeedback) }
    }, { initialProps: { value: conversation } })

    let saved!: Promise<void>
    act(() => { saved = result.current.settings.changePermissionMode('full_access') })
    expect(result.current.settings.permissionMode).toBe('full_access')
    rerender({ value: { ...conversation, updated_at: '2026-08-02T00:00:01Z' } })
    expect(result.current.settings.permissionMode).toBe('full_access')

    await act(async () => { await saved })
    expect(api).toHaveBeenCalledOnce()
    expect(result.current.settings.permissionMode).toBe('full_access')
  })
})
