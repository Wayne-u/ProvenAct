import { fireEvent, render, screen } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChatComposer } from '../features/chat/ChatComposer'
import { slashCommands } from '../features/chat/commands'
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

function renderComposer(overrides: Partial<ComponentProps<typeof ChatComposer>> = {}) {
  const props: ComponentProps<typeof ChatComposer> = {
    input: '',
    onInput: vi.fn(),
    onSubmit: vi.fn(),
    onStop: vi.fn(),
    disabled: false,
    running: false,
    stopDisabled: false,
    profiles,
    profileId: 'profile-0',
    onProfile: vi.fn(),
    thinking: 'off',
    onThinking: vi.fn(),
    permissionMode: 'auto',
    onPermissionMode: vi.fn(),
    agentMode: 'default',
    onAgentMode: vi.fn(),
    planCompleted: false,
    mentionOptions: [],
    onMention: vi.fn(),
    contextControl: <button type="button">上下文</button>,
    slashCommandOptions: slashCommands,
    ...overrides,
  }
  render(<ChatComposer {...props} />)
  return props
}

describe('ChatComposer', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('uses matching rounded menus for model, mode, Thinking, and permissions', () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const onProfile = vi.fn()
    const onThinking = vi.fn()
    renderComposer({ onProfile, onThinking })

    expect(screen.getByPlaceholderText(/输入问题/)).toHaveAttribute('rows', '1')
    fireEvent.click(screen.getByLabelText('模型'))
    expect(screen.getByRole('listbox', { name: '模型选项' })).toHaveClass('select-menu-popover')
    fireEvent.click(screen.getByRole('option', { name: /备用模型/ }))
    expect(onProfile).toHaveBeenCalledWith('profile-1')

    fireEvent.click(screen.getByLabelText('Thinking'))
    expect(screen.getByRole('listbox', { name: 'Thinking选项' })).toHaveClass('select-menu-popover')
    fireEvent.click(screen.getByRole('option', { name: 'Thinking 高' }))
    expect(onThinking).toHaveBeenCalledWith('high')

    const onAgentMode = vi.fn()
    const onPermissionMode = vi.fn()
    renderComposer({ onAgentMode, onPermissionMode })
    fireEvent.click(screen.getAllByLabelText('运行模式').at(-1)!)
    expect(screen.getByRole('listbox', { name: '运行模式选项' })).toHaveTextContent('独立调查与规划')
    fireEvent.click(screen.getByRole('option', { name: /Plan/ }))
    expect(onAgentMode).toHaveBeenCalledWith('plan')

    fireEvent.click(screen.getAllByLabelText('权限模式').at(-1)!)
    expect(screen.getByRole('listbox', { name: '权限模式选项' })).toHaveTextContent('仅对检测到的风险操作请求批准')
    fireEvent.click(screen.getByRole('option', { name: /完全访问权限/ }))
    expect(onPermissionMode).toHaveBeenCalledWith('full_access')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('switches a completed Plan to Default without submitting', () => {
    const onAgentMode = vi.fn()
    const onSubmit = vi.fn()
    renderComposer({ agentMode: 'plan', planCompleted: true, onAgentMode, onSubmit })

    fireEvent.click(screen.getByRole('button', { name: '切换到 Default' }))

    expect(onAgentMode).toHaveBeenCalledWith('default')
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('keeps chat available without mounted RAG sources', () => {
    renderComposer({ input: '普通聊天' })

    expect(screen.getByPlaceholderText(/输入问题/)).toBeEnabled()
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled()
  })

  it('replaces the icon-only send action with a stop action while running', () => {
    const onStop = vi.fn()
    renderComposer({ disabled: true, running: true, onStop })

    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '停止回答' }))
    expect(onStop).toHaveBeenCalledOnce()
  })

  it('keeps keyboard command selection visible in a long menu', () => {
    const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView')
    const commands = Array.from({ length: 12 }, (_, index) => ({
      name: `/command-${index}`,
      usage: `/command-${index}`,
      description: `命令 ${index}`,
    }))
    renderComposer({ input: '/', slashCommandOptions: commands })

    const input = screen.getByPlaceholderText(/输入问题/)
    for (let index = 0; index < 9; index += 1) fireEvent.keyDown(input, { key: 'ArrowDown' })

    expect(screen.getAllByRole('option')[9]).toHaveAttribute('aria-selected', 'true')
    expect(scrollIntoView).toHaveBeenLastCalledWith({ block: 'nearest' })
  })
})
