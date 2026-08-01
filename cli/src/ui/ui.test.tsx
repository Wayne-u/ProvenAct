import {Text} from 'ink'
import {render} from 'ink-testing-library'
import {mkdtemp, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {describe, expect, it, vi} from 'vitest'

import type {Message} from '../domain/chat.js'
import type {ResourceItem} from '../domain/resources.js'
import type {SkillSummary} from '../core/schemas.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import {App} from './App.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {CommandMenu, commandsForSkills} from './CommandMenu.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {createTheme} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'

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

const completedAssistant: Message = {
  id: 'assistant-1', role: 'assistant', content: '第一轮任务已经完成', citations: [],
  model_label: 'OpenCode Go', status: 'completed', error: null, references: [], attachments: [],
  run_id: 'run-completed-1', run_status: 'succeeded', created_at: timestamp,
}

const resources: ResourceItem[] = [
  {id: 'file:src/app.ts', kind: 'file', label: 'src/app.ts', detail: '项目文件', path: 'D:\\work\\src\\app.ts'},
  {id: 'kb:docs', kind: 'reference', label: '产品文档', detail: '知识库', reference: {kind: 'knowledge_base', knowledge_base_id: 'docs'}},
]

const skill: SkillSummary = {
  name: 'review-code', description: '审查当前代码', version: '1', argument_hint: '[范围]', when_to_use: '',
  allowed_tools: [], paths: [], user_invocable: true, model_invocable: true, source: 'project',
  relative_path: '.claude/skills/review-code/SKILL.md', sha256: 'a'.repeat(64), enabled: true,
  valid: true, removable: true, errors: [], shadowed_source: null,
}

describe('terminal UI', () => {
  it('renders the branded context and opens the context picker', async () => {
    const context = {navigation, messages: []}
    const onProject = vi.fn(async () => context)
    const instance = render(
      <App
        initial={context}
        themeMode="dark"
        toolDetails={false}
        onProject={onProject}
        onConversation={async () => context}
        onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )

    expect(instance.lastFrame()).toContain('MY RAG')
    expect(instance.lastFrame()).toContain('从这里开始')
    expect(instance.lastFrame()).toContain('示例项目')
    expect(instance.lastFrame()).toContain('OpenCode Go')
    expect(instance.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令')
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
        toolDetails={false}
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

  it('previews slash commands and supports keyboard selection', async () => {
    const context = {navigation, messages: []}
    const instance = render(
      <App
        initial={context}
        themeMode="dark"
        toolDetails={false}
        onProject={async () => context}
        onConversation={async () => context}
        onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )

    instance.stdin.write('/')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(instance.lastFrame()).toContain('/session')
    expect(instance.lastFrame()).toContain('↑↓ 选择 · Enter 执行')
    instance.stdin.write('session')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('切换对话')
    expect(instance.lastFrame()).toContain('修复测试')
    expect(instance.lastFrame()).not.toContain('OpenCode Go  模型')
  })

  it('keeps every slash command row to one terminal line', () => {
    const longSkill = {...skill, description: `开头${'很长的说明'.repeat(80)}结尾标记`}
    const commands = commandsForSkills([longSkill]).filter((item) => item.skill)
    const instance = render(
      <CommandMenu commands={commands} selected={0} theme={createTheme('dark')} />,
      {columns: 64},
    )

    expect(instance.lastFrame()).toContain('/review-code')
    expect(instance.lastFrame()).not.toContain('结尾标记')
    expect(instance.lastFrame()?.split('\n').length).toBeLessThanOrEqual(3)
  })

  it('keeps parity with every web conversation command', () => {
    expect(commandsForSkills([]).map((item) => item.name)).toEqual(expect.arrayContaining([
      '/new', '/clear', '/rename', '/model', '/thinking', '/context', '/compact', '/help',
      '/permission', '/mode',
    ]))
  })

  it('opens visual model, thinking, and permission menus', async () => {
    const visualNavigation = {
      ...navigation,
      profiles: navigation.profiles.map((item) => ({...item, supports_vision: true})),
      profile: {...navigation.profiles[0]!, supports_vision: true},
    }
    const context = {navigation: visualNavigation, messages: []}
    const onPreference = vi.fn(async () => context)
    const props = {
      initial: context, themeMode: 'dark' as const, toolDetails: false,
      onProject: async () => context, onConversation: async () => context, onProfile: async () => context,
      onPreference, onPrompt: async () => { throw new Error('not called') },
    }

    const model = render(<App {...props} />)
    model.stdin.write('/model')
    await new Promise((resolve) => setTimeout(resolve, 10))
    model.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(model.lastFrame()).toContain('模型与视觉能力')
    expect(model.lastFrame()).toContain('视觉')

    const thinking = render(<App {...props} />)
    thinking.stdin.write('/thinking')
    await new Promise((resolve) => setTimeout(resolve, 10))
    thinking.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(thinking.lastFrame()).toContain('Thinking 强度')
    expect(thinking.lastFrame()).toContain('● 中')
    thinking.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    thinking.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onPreference).toHaveBeenCalledWith('thinking', 'high')

    const permission = render(<App {...props} />)
    permission.stdin.write('/permission')
    await new Promise((resolve) => setTimeout(resolve, 10))
    permission.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(permission.lastFrame()).toContain('权限模式')
    expect(permission.lastFrame()).toContain('请求批准')
    expect(permission.lastFrame()).toContain('完全访问权限')
    permission.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    permission.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onPreference).toHaveBeenCalledWith('permission', 'auto')

    const agent = render(<App {...props} />)
    agent.stdin.write('/mode')
    await new Promise((resolve) => setTimeout(resolve, 10))
    agent.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(agent.lastFrame()).toContain('Agent mode')
    expect(agent.lastFrame()).toContain('Plan mode')
  })

  it('matches the web conversation commands for context and session actions', async () => {
    const contextBudget = {
      context_window: 200_000, input_limit: 180_000, used_tokens: 12_000,
      model_visible_tokens: 15_000, remaining_tokens: 165_000, active_run_id: null,
      generation_id: 'generation-1', context_epoch: 0, compaction_trigger_tokens: 145_000,
      compaction_target_tokens: 54_000, compaction_trigger_ratio: 0.81, compaction_target_ratio: 0.3,
      system_tokens: 2_000, semantic_tokens: 3_000, dialogue_tokens: 7_000,
      historical_tool_context_tokens: 0, tool_schema_tokens: 2_000, skill_catalog_tokens: 800,
      active_skill_tokens: 200, active_tool_context_tokens: 0,
    }
    const context = {navigation, messages: [], contextBudget}
    const onRename = vi.fn(async () => context)
    const onCompact = vi.fn(async () => context)
    const onClear = vi.fn(async () => context)
    const props = {
      initial: context, themeMode: 'dark' as const, toolDetails: false,
      onProject: async () => context, onConversation: async () => context, onProfile: async () => context,
      onRename, onCompact, onClear, onPrompt: async () => { throw new Error('not called') },
    }

    const budget = render(<App {...props} />)
    budget.stdin.write('/context')
    await new Promise((resolve) => setTimeout(resolve, 10))
    budget.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(budget.lastFrame()).toContain('上下文预算')
    expect(budget.lastFrame()).toContain('当前模型输入')

    const rename = render(<App {...props} />)
    rename.stdin.write('/rename 新会话名称')
    await new Promise((resolve) => setTimeout(resolve, 10))
    rename.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onRename).toHaveBeenCalledWith('新会话名称')

    const compact = render(<App {...props} />)
    compact.stdin.write('/compact')
    await new Promise((resolve) => setTimeout(resolve, 10))
    compact.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onCompact).toHaveBeenCalledOnce()

    const clear = render(<App {...props} />)
    clear.stdin.write('/clear')
    await new Promise((resolve) => setTimeout(resolve, 10))
    clear.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(clear.lastFrame()).toContain('确认清空')
    clear.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    clear.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onClear).toHaveBeenCalledOnce()
  })

  it('selects files and knowledge bases through the at-resource menu', async () => {
    const context = {navigation, messages: [], resources}
    const fileInstance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    fileInstance.stdin.write('@src')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('@src/app.ts')
    fileInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('待发送 · 1 个附件 · 0 个引用')

    const knowledgeInstance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    knowledgeInstance.stdin.write('@产品')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(knowledgeInstance.lastFrame()).toContain('@产品文档')
    knowledgeInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(knowledgeInstance.lastFrame()).toContain('待发送 · 0 个附件 · 1 个引用')
  })

  it('loads a dropped file path from terminal bracketed paste', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'my-rag-ui-drop-'))
    const file = join(directory, 'dragged file.txt')
    await writeFile(file, 'dragged')
    const context = {navigation, messages: []}
    try {
      const instance = render(
        <App
          initial={context} themeMode="dark" toolDetails={false}
          onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
          onPrompt={async () => { throw new Error('not called') }}
        />,
      )
      instance.stdin.write(`\u001b[200~"${file}"\u001b[201~`)
      await new Promise((resolve) => setTimeout(resolve, 30))
      expect(instance.lastFrame()).toContain('待发送 · 1 个附件 · 0 个引用')
      expect(instance.lastFrame()).toContain('已加载 1 个拖入文件')
    } finally {
      await rm(directory, {recursive: true, force: true})
    }
  })

  it('exposes user-invocable skills as executable slash commands', async () => {
    const context = {navigation, messages: [], skills: [skill]}
    const onPrompt = vi.fn(async () => new Promise<never>(() => undefined))
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={onPrompt}
      />,
    )
    instance.stdin.write('/review-code')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(instance.lastFrame()).toContain('审查当前代码')
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(instance.lastFrame()).toContain('Skill · review-code')
    instance.stdin.write('检查入口')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onPrompt).toHaveBeenCalledOnce()
    expect(onPrompt.mock.calls[0]?.[5]).toBe('review-code')
  })

  it('creates, forks, and reverts sessions from slash commands', async () => {
    const home = {navigation, messages: []}
    const session = {navigation, messages: [completedAssistant]}
    const onNewConversation = vi.fn(async () => session)
    const newInstance = render(
      <App
        initial={home} themeMode="dark" toolDetails={false}
        onProject={async () => home} onConversation={async () => session} onProfile={async () => home}
        onNewConversation={onNewConversation} onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    newInstance.stdin.write('/new')
    await new Promise((resolve) => setTimeout(resolve, 10))
    newInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onNewConversation).toHaveBeenCalledOnce()

    const onFork = vi.fn(async () => session)
    const forkInstance = render(
      <App
        initial={session} themeMode="dark" toolDetails={false}
        onProject={async () => home} onConversation={async () => session} onProfile={async () => session}
        onFork={onFork} onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    forkInstance.stdin.write('/folk')
    await new Promise((resolve) => setTimeout(resolve, 10))
    forkInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onFork).toHaveBeenCalledWith('run-completed-1')

    const onRollback = vi.fn(async () => session)
    const revertInstance = render(
      <App
        initial={session} themeMode="dark" toolDetails={false}
        onProject={async () => home} onConversation={async () => session} onProfile={async () => session}
        onRollback={onRollback} onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    revertInstance.stdin.write('/revert')
    await new Promise((resolve) => setTimeout(resolve, 10))
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(revertInstance.lastFrame()).toContain('选择要保留的历史检查点')
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(revertInstance.lastFrame()).toContain('回退检查点')
    expect(revertInstance.lastFrame()).toContain('仅会话')
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onRollback).toHaveBeenCalledWith('run-completed-1', 'context')
  })

  it('keeps the welcome panel concise on narrow terminals', () => {
    const instance = render(<WelcomePanel navigation={navigation} theme={createTheme('dark')} narrow />)

    expect(instance.lastFrame()).toContain('从这里开始')
    expect(instance.lastFrame()).toContain('梳理当前项目')
    expect(instance.lastFrame()).not.toContain('分析一个文件')
    expect(instance.lastFrame()).not.toContain('本地优先 · 流式响应')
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

  it('shows approval risk context and accepts a one-time decision', async () => {
    const onDecision = vi.fn()
    const instance = render(
      <ApprovalPrompt
        theme={createTheme('dark')}
        approval={{
          id: 'approval-1', call_id: 'call-1', tool_name: 'shell', status: 'pending', decision: '',
          reason: '将修改工作区', risk_types: ['write'], targets: ['src/app.ts'],
          command: 'npm test', cwd: 'D:\\work', permission_requests: [], plan_hash: '',
          policy_hash: '', can_grant_conversation: true,
        }}
        onDecision={onDecision}
      />,
    )

    expect(instance.lastFrame()).toContain('npm test')
    expect(instance.lastFrame()).toContain('src/app.ts')
    instance.stdin.write('1')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onDecision).toHaveBeenCalledWith('once')
  })

  it('keeps tool details collapsed until explicitly enabled', () => {
    const event = {
      id: 9, event_type: 'tool_finished', status: 'succeeded', title: '读取文件', detail: '',
      fields: [], citations: [], created_at: timestamp,
      tool: {
        id: 'tool-1', call_id: 'call-1', tool_name: 'read_file', display_name: '读取文件',
        status: 'succeeded', summary: '读取 src/app.ts', elapsed_ms: 12,
        parameters: [{label: '路径', value: 'src/app.ts'}], results: [], citations: [],
        artifact_available: false, artifact_media_type: null, artifact_byte_count: null,
        error: null, error_code: '',
      },
    }
    const items = [{kind: 'event' as const, id: 'event-9', event}]
    const theme = createTheme('dark')
    const instance = render(<Transcript items={items} theme={theme} details={false} renderKey="collapsed" />)

    expect(instance.lastFrame()).toContain('✓ 读取文件 · 读取 src/app.ts')
    expect(instance.lastFrame()).not.toContain('参数 ·')
    const expanded = render(<Transcript items={items} theme={theme} details renderKey="expanded" />)
    expect(expanded.lastFrame()).toContain('参数 · 路径: src/app.ts')
  })
})
