import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChatComposer } from '../features/chat/ChatComposer'
import type { ModelProfile } from '../shared/types'

const profiles: ModelProfile[] = ['主模型', '备用模型'].map((name, index) => ({
  id: `profile-${index}`,
  name,
  kind: 'chat',
  provider: 'opencode_go',
  base_url: 'https://example.com/v1',
  model: index ? 'mimo-v2.5' : 'deepseek-v4-flash',
  dimensions: null,
  context_window: 200000,
  max_output_tokens: 16000,
  is_enabled: true,
  is_default: index === 0,
  has_api_key: true,
  is_local: false,
  created_at: '2026-07-14T00:00:00Z',
}))

describe('ChatComposer', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('uses matching rounded menus for model and Thinking selection', () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const onProfile = vi.fn()
    const onThinking = vi.fn()
    render(<ChatComposer input="" onInput={vi.fn()} onSubmit={vi.fn()} disabled={false} profiles={profiles} profileId="profile-0" onProfile={onProfile} thinking="off" onThinking={onThinking} folders={[]} deepResearch={false} deepResearchAvailable onDeepResearch={vi.fn()} researchPreferences={{ parallel: 3, tools: 32 }} onResearchPreferences={vi.fn()} settingsOpen={false} onSettingsOpen={vi.fn()} contextControl={<button type="button">上下文</button>} workspaceControl={<button type="button">工作区</button>} />)

    expect(screen.getByPlaceholderText(/输入问题/)).toHaveAttribute('rows', '1')
    fireEvent.click(screen.getByLabelText('模型'))
    expect(screen.getByRole('listbox', { name: '模型选项' })).toHaveClass('composer-select-menu')
    fireEvent.click(screen.getByRole('option', { name: /备用模型/ }))
    expect(onProfile).toHaveBeenCalledWith('profile-1')

    fireEvent.click(screen.getByLabelText('Thinking'))
    expect(screen.getByRole('listbox', { name: 'Thinking选项' })).toHaveClass('composer-select-menu')
    fireEvent.click(screen.getByRole('option', { name: 'Thinking 高' }))
    expect(onThinking).toHaveBeenCalledWith('high')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('keeps ordinary chat usable while disabling Deep Research without RAG', () => {
    render(<ChatComposer input="普通聊天" onInput={vi.fn()} onSubmit={vi.fn()} disabled={false} profiles={profiles} profileId="profile-0" onProfile={vi.fn()} thinking="off" onThinking={vi.fn()} folders={[]} deepResearch={false} deepResearchAvailable={false} onDeepResearch={vi.fn()} researchPreferences={{ parallel: 3, tools: 32 }} onResearchPreferences={vi.fn()} settingsOpen={false} onSettingsOpen={vi.fn()} contextControl={<button type="button">上下文</button>} workspaceControl={<button type="button">工作区</button>} />)

    expect(screen.getByPlaceholderText(/输入问题/)).toBeEnabled()
    expect(screen.getByRole('button', { name: '深度研究' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '深度研究设置' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled()
  })
})
