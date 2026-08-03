import { fireEvent, render, screen, within } from '@testing-library/react'
import type { ComponentProps } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { ChatComposer } from '../features/chat/ChatComposer'
import { projectCommands, slashCommands } from '../features/chat/commands'
import type { ModelProfile, SkillSummary } from '../shared/types'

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
  supports_vision: index === 1,
  is_enabled: true,
  is_default: index === 0,
  has_api_key: true,
  is_local: false,
  created_at: '2026-07-14T00:00:00Z',
}))

const skill: SkillSummary = {
  name: 'review',
  description: '检查代码',
  version: '1',
  argument_hint: '[范围]',
  when_to_use: '需要代码审查时',
  allowed_tools: ['read_file'],
  user_invocable: true,
  model_invocable: true,
  source: 'project',
  relative_path: '.claude/skills/review/SKILL.md',
  paths: [],
  sha256: 'a'.repeat(64),
  enabled: true,
  valid: true,
  removable: true,
  errors: [],
  shadowed_source: null,
}

function renderComposer(overrides: Partial<ComponentProps<typeof ChatComposer>> = {}) {
  const props: ComponentProps<typeof ChatComposer> = {
    input: '',
    onInput: vi.fn(),
    onSubmit: vi.fn(),
    onStop: vi.fn(),
    disabled: false,
    followUpBlocked: false,
    agentDisabled: false,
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
    skills: [skill],
    selectedSkill: null,
    onSkill: vi.fn(),
    attachments: [],
    onFiles: vi.fn(),
    onRemoveAttachment: vi.fn(),
    mentionOptions: [],
    onMention: vi.fn(),
    contextControl: <button type="button">上下文</button>,
    slashCommandOptions: slashCommands,
    ...overrides,
  }
  return { props, ...render(<ChatComposer {...props} />) }
}

describe('ChatComposer', () => {
  it('keeps two lines fixed and grows when a third line appears', () => {
    const { props, rerender } = renderComposer({ input: '一\n二' })
    const input = screen.getByPlaceholderText('随心输入')
    expect(input).toHaveStyle({ height: '44px' })

    Object.defineProperty(input, 'scrollHeight', { configurable: true, value: 64 })
    rerender(<ChatComposer {...props} input={'一\n二\n三'} />)
    expect(input).toHaveStyle({ height: '64px' })
  })

  it('uses a six-stop Thinking slider and advanced model list', () => {
    const onProfile = vi.fn()
    const onThinking = vi.fn()
    renderComposer({ onProfile, onThinking })

    expect(screen.getByPlaceholderText('随心输入')).toHaveAttribute('rows', '2')
    expect(screen.getByLabelText('模型')).toHaveTextContent('deepseek-v4-flash')
    fireEvent.click(screen.getByLabelText('模型'))
    expect(screen.queryByText('Thinking')).not.toBeInTheDocument()
    const slider = screen.getByLabelText('Thinking 强度')
    fireEvent.change(slider, { target: { value: '3' } })
    expect(onThinking).not.toHaveBeenCalled()
    fireEvent.pointerUp(slider)
    expect(onThinking).toHaveBeenCalledWith('high')
    fireEvent.change(slider, { target: { value: '5' } })
    fireEvent.pointerUp(slider)
    expect(onThinking).toHaveBeenLastCalledWith('max')

    fireEvent.click(screen.getByRole('button', { name: '高级' }))
    const visionModel = screen.getByRole('button', { name: /备用模型/ })
    expect(within(visionModel).getByText('视觉', { selector: '.composer-vision-tag' })).toBeInTheDocument()
    fireEvent.click(visionModel)
    expect(onProfile).toHaveBeenCalledWith('profile-1')
  })

  it('opens files, Plan mode, and Skills from the plus menu', () => {
    const onAgentMode = vi.fn()
    const onSkill = vi.fn()
    renderComposer({ onAgentMode, onSkill })

    fireEvent.click(screen.getByLabelText('添加'))
    expect(screen.getByText('添加文件')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /计划模式/ }))
    expect(onAgentMode).toHaveBeenCalledWith('plan')

    fireEvent.click(screen.getByLabelText('添加'))
    fireEvent.click(screen.getByRole('button', { name: /review/ }))
    expect(onSkill).toHaveBeenCalledWith('review')
  })

  it('selects a slash Skill with the same chip behavior as the plus menu', () => {
    const onSkill = vi.fn()
    const onInput = vi.fn()
    renderComposer({
      input: '/review',
      onSkill,
      onInput,
      slashCommandOptions: projectCommands([skill]),
    })

    fireEvent.keyDown(screen.getByPlaceholderText('随心输入'), { key: 'Enter' })

    expect(onSkill).toHaveBeenCalledWith('review')
    expect(onInput).toHaveBeenCalledWith('')
  })

  it('removes an inline Skill atomically with Backspace', () => {
    const onSkill = vi.fn()
    renderComposer({ selectedSkill: 'review', onSkill })

    const input = screen.getByPlaceholderText('随心输入')
    fireEvent.keyDown(input, { key: 'Backspace' })

    expect(onSkill).toHaveBeenCalledWith(null)
  })

  it('switches a completed Plan to Default without submitting', () => {
    const onAgentMode = vi.fn()
    const onSubmit = vi.fn()
    renderComposer({ agentMode: 'plan', planCompleted: true, onAgentMode, onSubmit })

    fireEvent.click(screen.getByRole('button', { name: /计划完成/ }))

    expect(onAgentMode).toHaveBeenCalledWith('default')
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('allows attachment-only sends', () => {
    renderComposer({
      attachments: [{
        source: 'local',
        id: 'attachment-1',
        ordinal: 0,
        file: new File(['content'], 'notes.txt', { type: 'text/plain' }),
        previewUrl: null,
        isImage: false,
      }],
    })

    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled()
  })

  it('keeps queue send and stop together while running', () => {
    const onStop = vi.fn()
    renderComposer({ input: '下一条', running: true, onStop })

    expect(screen.getByRole('button', { name: '加入队列' })).toBeEnabled()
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

    const input = screen.getByPlaceholderText('随心输入')
    for (let index = 0; index < 9; index += 1) fireEvent.keyDown(input, { key: 'ArrowDown' })

    expect(screen.getAllByRole('option')[9]).toHaveAttribute('aria-selected', 'true')
    expect(scrollIntoView).toHaveBeenLastCalledWith({ block: 'nearest' })
  })
})
