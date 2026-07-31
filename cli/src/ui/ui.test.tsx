import {Text} from 'ink'
import {render} from 'ink-testing-library'
import {describe, expect, it, vi} from 'vitest'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {App} from './App.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {createTheme} from './theme.js'

const timestamp = '2026-07-31T00:00:00Z'
const navigation: NavigationSnapshot = {
  projects: [{
    id: 'project-1', name: '示例项目', root_path: 'D:\\work', archived_at: null,
    created_at: timestamp, updated_at: timestamp, knowledge_bases: [],
  }],
  conversations: [{
    id: 'conversation-1', project_id: 'project-1', title: '修复测试',
    chat_profile_id: 'profile-1', thinking_enabled: true, thinking_effort: 'medium',
    permission_mode: 'ask', agent_mode: 'default', active_run_status: null,
    archived_at: null, created_at: timestamp, updated_at: timestamp,
  }],
  profiles: [{
    id: 'profile-1', name: 'OpenCode Go', kind: 'chat', provider: 'opencode_go',
    base_url: 'https://example.test', model: 'mimo-v2.5', dimensions: null,
    context_window: 200_000, max_output_tokens: 32_000, is_enabled: true,
    is_default: true, supports_vision: false, has_api_key: true, is_local: false,
    created_at: timestamp,
  }],
  project: undefined,
  conversation: undefined,
  profile: undefined,
}
navigation.project = navigation.projects[0]
navigation.conversation = navigation.conversations[0]
navigation.profile = navigation.profiles[0]

describe('terminal UI', () => {
  it('renders the branded context and opens the context picker', async () => {
    const context = {navigation, messages: []}
    const onProject = vi.fn(async () => context)
    const instance = render(
      <App
        initial={context}
        themeMode="dark"
        onProject={onProject}
        onConversation={async () => context}
        onProfile={async () => context}
      />,
    )

    expect(instance.lastFrame()).toContain('MY RAG')
    expect(instance.lastFrame()).toContain('示例项目 / 修复测试')
    instance.stdin.write('\x10')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(instance.lastFrame()).toContain('切换上下文')
    expect(instance.lastFrame()).toContain('OpenCode Go')
  })

  it('renders the latest streaming assistant snapshot', async () => {
    const context = {navigation, messages: []}
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      onUpdate({runId: 'run-1', cursor: 2, text: '正在检查代码', status: 'running', activity: '生成回答'})
      return new Promise<never>(() => undefined)
    })
    const instance = render(
      <App
        initial={context}
        themeMode="dark"
        onProject={async () => context}
        onConversation={async () => context}
        onProfile={async () => context}
        onPrompt={onPrompt}
      />,
    )

    instance.stdin.write('检查')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onPrompt).toHaveBeenCalledOnce()
    expect(instance.lastFrame()).toContain('正在检查代码')
  })

  it('renders terminal markdown without emitting HTML', () => {
    const instance = render(
      <TerminalMarkdown
        theme={createTheme('dark')}
        text={'# 结果\n\n- **通过**\n\n`code` [链接](https://example.test)\n\n<script>x</script>'}
      />,
    )

    expect(instance.lastFrame()).toContain('结果')
    expect(instance.lastFrame()).toContain('• 通过')
    expect(instance.lastFrame()).toContain('https://example.test')
    expect(instance.lastFrame()).toContain('<script>x</script>')
  })

  it('removes all explicit colors when NO_COLOR is present', () => {
    const theme = createTheme('dark', {NO_COLOR: '1'})
    const instance = render(<Text color={theme.accent ?? undefined}>状态文本</Text>)
    expect(theme.colorEnabled).toBe(false)
    expect(instance.lastFrame()).toBe('状态文本')
  })
})
