import {Text} from 'ink'
import {render} from 'ink-testing-library'
import {mkdtemp, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {describe, expect, it, vi} from 'vitest'

import type {Message, RunEvent} from '../domain/chat.js'
import {App} from './App.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {CommandMenu, commandsForSkills} from './CommandMenu.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {createTheme} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'
import {ManagementPanel} from './ManagementPanel.js'
import {CollectionPicker} from './CollectionPicker.js'
import {StatusBar} from './StatusBar.js'
import {messageItems} from './appTimeline.js'
import {completedAssistant, navigation, preferenceContext, resources, skill, toolEvent, userMessage} from './testFixtures.js'

describe('terminal UI', () => {
  it('enters unrestricted shell mode and streams user command output', async () => {
    const context = {navigation, messages: []}
    const shellEvent: RunEvent = {
      ...toolEvent,
      event_type: 'manual_shell_progress',
      status: 'running',
      detail: 'shell-output',
      tool: {
        ...toolEvent.tool!,
        display_name: 'User Shell',
        parameters: [{label: '命令', value: 'Write-Output ok'}],
      },
    }
    const onShell = vi.fn(async (_command: string, onUpdate: (state: unknown) => void) => {
      onUpdate({
        runId: 'shell-run', cursor: 2, text: '', status: 'running',
        activity: 'User Shell', event: shellEvent,
      })
      return new Promise<never>(() => undefined)
    })
    const onCancel = vi.fn(async () => undefined)
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }} onShell={onShell} onCancel={onCancel}
      />,
    )

    instance.stdin.write('!')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(instance.lastFrame()).toContain('Shell · PowerShell')
    expect(instance.lastFrame()).toContain('Unrestricted')
    expect(instance.lastFrame()).not.toContain('!')
    expect(onShell).not.toHaveBeenCalled()
    instance.stdin.write('\x7f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Build ·'))
    expect(instance.lastFrame()).not.toContain('Shell · PowerShell')
    instance.stdin.write('!')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Shell · PowerShell'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Shell · PowerShell'))
    expect(instance.lastFrame()).toContain('Unrestricted')
    expect(onShell).not.toHaveBeenCalled()

    instance.stdin.write('Write-Output ok')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onShell).toHaveBeenCalledWith('Write-Output ok', expect.any(Function)))
    expect(instance.lastFrame()).toContain('! Write-Output ok')
    expect(instance.lastFrame()).toContain('shell-output')
    instance.stdin.write('\x03')
    await vi.waitFor(() => expect(onCancel).toHaveBeenCalledWith('shell-run'))
  })

  it('groups active and archived conversations and archives with Ctrl+D', async () => {
    const data = {
      kind: 'conversation' as const,
      active: [{id: 'active', label: '当前会话', description: '未归档', current: true}],
      archived: [{id: 'archived', label: '旧会话', description: '已归档', current: false}],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<CollectionPicker
      initial={data} theme={createTheme('dark')} onSelect={async () => ({navigation, messages: []})}
      onAction={onAction} onContext={() => undefined} onClose={() => undefined}
    />)

    expect(instance.lastFrame()).toContain('未归档')
    expect(instance.lastFrame()).toContain('已归档')
    instance.stdin.write('\x04')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onAction).toHaveBeenCalledWith({kind: 'archive', entity: 'conversation', id: 'active'})
  })

  it('requires a second Ctrl+D before permanently deleting an archived project', async () => {
    const data = {
      kind: 'project' as const, active: [],
      archived: [{id: 'archived', label: '旧项目', description: 'D:\\old', current: false}],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<CollectionPicker
      initial={data} theme={createTheme('dark')} onSelect={async () => ({navigation, messages: []})}
      onAction={onAction} onContext={() => undefined} onClose={() => undefined}
    />)

    instance.stdin.write('\x04')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onAction).not.toHaveBeenCalled()
    expect(instance.lastFrame()).toContain('再次按 Ctrl+D')
    instance.stdin.write('\x04')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onAction).toHaveBeenCalledWith({kind: 'delete', entity: 'project', id: 'archived'})
  })

  it('restores an archived conversation into the active group without entering it', async () => {
    const initial = {
      kind: 'conversation' as const, active: [],
      archived: [{id: 'archived', label: '旧会话', description: '已归档', current: false}],
    }
    const restored = {
      kind: 'conversation' as const,
      active: [{id: 'archived', label: '旧会话', description: '未归档', current: false}], archived: [],
    }
    const onAction = vi.fn(async () => ({data: restored, context: {navigation, messages: []}}))
    const onSelect = vi.fn()
    const onClose = vi.fn()
    const instance = render(<CollectionPicker
      initial={initial} theme={createTheme('dark')} onSelect={onSelect}
      onAction={onAction} onContext={() => undefined} onClose={onClose}
    />)

    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onAction).toHaveBeenCalledWith({
      kind: 'restore', entity: 'conversation', id: 'archived',
    }))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('旧会话  未归档'))
    expect(onSelect).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(instance.lastFrame()).toContain('未归档')
  })

  it('wraps collection navigation from the first item to the last', async () => {
    const data = {
      kind: 'project' as const,
      active: [
        {id: 'first', label: '第一个', description: 'D:\\first', current: true},
        {id: 'last', label: '最后一个', description: 'D:\\last', current: false},
      ],
      archived: [],
    }
    const onSelect = vi.fn()
    const instance = render(<CollectionPicker
      initial={data} theme={createTheme('dark')} onSelect={onSelect}
      onAction={async () => ({data, context: {navigation, messages: []}})}
      onContext={() => undefined} onClose={() => undefined}
    />)

    instance.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('❯   最后一个'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onSelect).toHaveBeenCalledWith('last'))
  })

  it('saves checked knowledge bases as one batch', async () => {
    const data = {
      kind: 'knowledge' as const, project: navigation.project, skills: [],
      knowledgeBases: [{
        id: 'kb-1', name: '规范库', description: '团队规范', embedding_profile_id: null,
        evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null,
        rag_state: 'ready', created_at: '2026-08-01T00:00:00Z', updated_at: '2026-08-01T00:00:00Z',
      }],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<ManagementPanel initial={data} theme={createTheme('dark')} onAction={onAction} onContext={() => undefined} onClose={() => undefined} />)

    expect(instance.lastFrame()).toContain('知识库挂载')
    expect(instance.lastFrame()).toContain('[ ] 规范库')
    instance.stdin.write(' ')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[x] 规范库'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onAction).toHaveBeenCalledWith({kind: 'save-knowledge', ids: ['kb-1']}, 'knowledge'))
  })

  it('requires a second Ctrl+D before uninstalling a skill', async () => {
    const invalidSkill = {...skill, name: 'broken', valid: false, removable: true, errors: ['invalid']}
    const data = {
      kind: 'skills' as const, project: navigation.project,
      skills: [invalidSkill], knowledgeBases: [],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<ManagementPanel initial={data} theme={createTheme('dark')} onAction={onAction} onContext={() => undefined} onClose={() => undefined} />)

    instance.stdin.write('\x04')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onAction).not.toHaveBeenCalled()
    expect(instance.lastFrame()).toContain('再次按 Ctrl+D')
    instance.stdin.write('\x04')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onAction).toHaveBeenCalledWith({
      kind: 'delete-skill', name: 'broken', sha256: invalidSkill.sha256,
    }, 'skills')
  })

  it('saves all pending skill switches with Enter', async () => {
    const second = {...skill, name: 'write-docs', sha256: 'b'.repeat(64), enabled: false}
    const data = {
      kind: 'skills' as const, project: navigation.project,
      skills: [skill, second], knowledgeBases: [],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<ManagementPanel initial={data} theme={createTheme('dark')} onAction={onAction} onContext={() => undefined} onClose={() => undefined} />)

    instance.stdin.write(' ')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[ ] /review-code'))
    instance.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 0))
    instance.stdin.write(' ')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[x] /write-docs'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onAction).toHaveBeenCalledWith({
      kind: 'save-skills',
      states: [
        {name: 'review-code', enabled: false, sha256: skill.sha256},
        {name: 'write-docs', enabled: true, sha256: second.sha256},
      ],
    }, 'skills'))
  })

  it('searches skills and wraps selection to the last result', async () => {
    const second = {...skill, name: 'write-docs', sha256: 'b'.repeat(64), enabled: false}
    const data = {
      kind: 'skills' as const, project: navigation.project,
      skills: [skill, second], knowledgeBases: [],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const searched = render(<ManagementPanel
      initial={data} theme={createTheme('dark')} onAction={onAction}
      onContext={() => undefined} onClose={() => undefined}
    />)

    searched.stdin.write('write')
    await vi.waitFor(() => expect(searched.lastFrame()).toContain('/write-docs'))
    expect(searched.lastFrame()).not.toContain('/review-code')

    const wrapped = render(<ManagementPanel
      initial={data} theme={createTheme('dark')} onAction={onAction}
      onContext={() => undefined} onClose={() => undefined}
    />)
    wrapped.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(wrapped.lastFrame()).toContain('❯ [ ] /write-docs'))
    wrapped.stdin.write(' ')
    await vi.waitFor(() => expect(wrapped.lastFrame()).toContain('[x] /write-docs'))
    wrapped.stdin.write('\r')
    await vi.waitFor(() => expect(onAction).toHaveBeenCalledWith({
      kind: 'save-skills',
      states: [{name: 'write-docs', enabled: true, sha256: second.sha256}],
    }, 'skills'))
  })

  it('keeps knowledge selection read-only before a project exists', async () => {
    const data = {
      kind: 'knowledge' as const, project: undefined, skills: [],
      knowledgeBases: [{
        id: 'kb-1', name: '规范库', description: '团队规范', embedding_profile_id: null,
        evidence_threshold: 0.5, retrieval_available: true, retrieval_unavailable_reason: null,
        rag_state: 'ready', created_at: '2026-08-01T00:00:00Z', updated_at: '2026-08-01T00:00:00Z',
      }],
    }
    const onAction = vi.fn(async () => ({data, context: {navigation, messages: []}}))
    const instance = render(<ManagementPanel initial={data} theme={createTheme('dark')} onAction={onAction} onContext={() => undefined} onClose={() => undefined} />)

    instance.stdin.write(' ')
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(instance.lastFrame()).toContain('发送第一条消息创建项目')
    expect(onAction).not.toHaveBeenCalled()
  })

  it('shows an unregistered launch directory as a pending project', () => {
    const instance = render(<WelcomePanel
      navigation={{...navigation, project: undefined, conversation: undefined, workingDirectory: 'D:\\work\\empty'}}
      theme={createTheme('dark')}
      narrow={false}
    />)
    expect(instance.lastFrame()).toContain('empty（待创建）')
    expect(instance.lastFrame()).toContain('D:\\work\\empty')
    expect(instance.lastFrame()).toContain('╭─┬─╮')
    expect(instance.lastFrame()?.split('\n').length).toBeLessThanOrEqual(12)
  })

  it('truncates long welcome values inside a responsive card', () => {
    const longNavigation = {
      ...navigation,
      project: {...navigation.project!, name: '超长项目名称'.repeat(12), root_path: `D:\\${'nested\\'.repeat(20)}workspace`},
    }
    const instance = render(<WelcomePanel
      navigation={longNavigation} theme={createTheme('dark')} narrow columns={68}
      gitBranch={`feature/${'long-branch-'.repeat(12)}TAIL`}
    />, {columns: 68})

    expect(instance.lastFrame()).toContain('ProvenAct')
    expect(instance.lastFrame()).toContain('权限')
    expect(instance.lastFrame()).not.toContain('TAIL')
  })

  it('keeps fixed status slots from displacing trailing values', () => {
    const instance = render(<StatusBar status={{
      agentMode: 'default', model: `model-${'very-long-'.repeat(8)}`, thinking: 'maximum-thinking-effort',
      projectPath: `D:\\${'deep\\'.repeat(20)}project`, gitBranch: `feature/${'wide-'.repeat(12)}`,
      permission: 'full_access', contextPercent: 87,
    }} theme={createTheme('dark')} />, {columns: 120})

    expect(instance.lastFrame()).toContain('Full Access')
    expect(instance.lastFrame()).toContain('Context 87%')
    expect(instance.lastFrame()?.split('\n')).toHaveLength(1)
  })

  it('keeps trailing status values visible in a narrow terminal', () => {
    const instance = render(<StatusBar status={{
      agentMode: 'plan', model: `model-${'long-'.repeat(8)}`, thinking: 'maximum',
      projectPath: `D:\\${'deep\\'.repeat(12)}project`, gitBranch: `feature/${'wide-'.repeat(8)}`,
      permission: 'full_access', contextPercent: 92,
    }} theme={createTheme('dark')} />, {columns: 72})

    expect(instance.lastFrame()).toContain('Plan')
    expect(instance.lastFrame()).toContain('Full Access')
    expect(instance.lastFrame()).toContain('Context 92% used')
    expect(instance.lastFrame()?.split('\n')).toHaveLength(1)
  })

  it('uses spare status width before truncating realistic values', () => {
    const instance = render(<StatusBar status={{
      agentMode: 'default', model: 'mimo-v2.5', thinking: 'medium', projectPath: 'D:\\my-rag',
      gitBranch: 'codex/light-context-management', permission: 'ask', contextPercent: 2,
    }} theme={createTheme('dark')} />, {columns: 150})

    expect(instance.lastFrame()).toContain('codex/light-context-management')
    expect(instance.lastFrame()).toContain('Ask · Context 2% used')
    expect(instance.lastFrame()?.split('\n')).toHaveLength(1)
  })

  it('renders the branded context and opens the context picker', async () => {
    const context = {navigation: {...navigation, conversation: undefined}, messages: []}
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

    expect(instance.lastFrame()).toContain('ProvenAct')
    expect(instance.lastFrame()).toContain('准备就绪')
    expect(instance.lastFrame()).toContain('示例项目')
    expect(instance.lastFrame()).toContain('mimo-v2.5')
    expect(instance.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令')
    expect(instance.lastFrame()).not.toContain('❯ 输入消息')
    instance.stdin.write('\x10')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(instance.lastFrame()).toContain('切换上下文')
    expect(instance.lastFrame()).toContain('OpenCode Go')
  })

  it('renders the latest streaming assistant snapshot', async () => {
    const context = {navigation: {...navigation, conversation: undefined}, messages: []}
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
    expect(instance.lastFrame()).not.toContain('当前项目没有对话')
  })

  it('previews slash commands and supports keyboard selection', async () => {
    const context = {navigation, messages: []}
    const collection = {
      kind: 'conversation' as const,
      active: [{id: navigation.conversation!.id, label: navigation.conversation!.title, description: '未归档', current: true}],
      archived: [],
    }
    const instance = render(
      <App
        initial={context}
        themeMode="dark"
        toolDetails={false}
        onProject={async () => context}
        onConversation={async () => context}
        onProfile={async () => context}
        onOpenCollection={async () => ({data: collection, context})}
        onCollectionAction={async () => ({data: collection, context})}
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
    expect(instance.lastFrame()).toContain('会话管理')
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

  it('exposes the primary project and session management commands without redundant aliases', () => {
    const commands = commandsForSkills([]).map((item) => item.name)
    expect(commands).toEqual(expect.arrayContaining([
      '/new', '/clear', '/rename', '/model', '/thinking', '/context', '/compact', '/help',
      '/permission', '/mode', '/project', '/session', '/skills', '/knowledge',
    ]))
    expect(commands).not.toEqual(expect.arrayContaining(['/manage', '/archive', '/delete']))
  })

  it('opens Skill management from slash commands', async () => {
    const context = {navigation, messages: [], skills: [skill]}
    const data = {
      kind: 'skills' as const, project: navigation.project, skills: [skill], knowledgeBases: [],
    }
    const onOpenManager = vi.fn(async () => ({data, context}))
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onOpenManager={onOpenManager} onManageAction={async () => ({data, context})}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('/skills')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onOpenManager).toHaveBeenCalledWith('skills')
    expect(instance.lastFrame()).toContain('Skill 管理')
  })

  it('opens visual model, thinking, and permission menus', async () => {
    const visualNavigation = {
      ...navigation,
      profiles: navigation.profiles.map((item) => ({...item, supports_vision: true})),
      profile: {...navigation.profiles[0]!, supports_vision: true},
    }
    const context = {navigation: visualNavigation, messages: []}
    const onPreference = vi.fn(async () => preferenceContext(visualNavigation))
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
    expect(agent.lastFrame()).toContain('Build mode')
    expect(agent.lastFrame()).toContain('Plan mode')
  })

  it('switches Build and Plan modes with Shift+Tab', async () => {
    const context = {navigation, messages: [userMessage]}
    const planConversation = {...navigation.conversation!, agent_mode: 'plan' as const}
    const planNavigation = {...navigation, conversation: planConversation, conversations: [planConversation]}
    const planContext = preferenceContext(planNavigation)
    const onPreference = vi.fn(async () => planContext)
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPreference={onPreference} onPrompt={async () => { throw new Error('not called') }}
      />,
    )

    expect(instance.lastFrame()).toContain('Build ·')
    instance.stdin.write('/')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\u001b[Z')
    await new Promise((resolve) => setTimeout(resolve, 30))
    expect(onPreference).toHaveBeenCalledWith('agent', 'plan')
    expect(instance.lastFrame()).toContain('Plan ·')
    expect(instance.lastFrame()).toContain('/session')
    expect((instance.lastFrame() ?? '').match(/检查登录流程/gu)).toHaveLength(1)
    expect(instance.lastFrame()).not.toContain('已切换到')
  })

  it('matches the web conversation commands for context and session actions', async () => {
    const contextBudget = {
      context_window: 200_000, input_limit: 180_000, used_tokens: 12_000,
      model_visible_tokens: 15_000, remaining_tokens: 165_000, active_run_id: null,
      generation_id: 'generation-1', context_epoch: 0, compaction_trigger_tokens: 145_000,
      compaction_target_tokens: 54_000, compaction_trigger_ratio: 81, compaction_target_ratio: 30,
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
    expect(budget.lastFrame()).toContain('L3 触发 81% · 回落目标 30%')
    expect(budget.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令')
    budget.stdin.write('\u001b')
    await vi.waitFor(() => expect(budget.lastFrame()).not.toContain('上下文预算'))
    expect(budget.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令')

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
    expect(fileInstance.lastFrame()).toContain('[@ src/app.ts ×]')
    expect(fileInstance.lastFrame()).toContain('←→ 选择 · Backspace 删除')
    expect(fileInstance.lastFrame()).not.toContain('待发送 ·')
    fileInstance.stdin.write('@产品')
    await new Promise((resolve) => setTimeout(resolve, 10))
    fileInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('[@ 产品文档 ×]')
    fileInstance.stdin.write('\u001b[D')
    await new Promise((resolve) => setTimeout(resolve, 10))
    fileInstance.stdin.write('\x7f')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).not.toContain('[@ src/app.ts ×]')
    expect(fileInstance.lastFrame()).toContain('[@ 产品文档 ×]')
  })

  it('moves submitted attachments from the composer into the optimistic user message', async () => {
    const context = {navigation, messages: [], resources}
    const onPrompt = vi.fn(async () => new Promise<never>(() => undefined))
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={onPrompt}
    />)

    instance.stdin.write('@src')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('@src/app.ts'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[@ src/app.ts ×]'))
    instance.stdin.write('@产品')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('@产品文档'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[@ 产品文档 ×]'))
    instance.stdin.write('检查附件')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onPrompt).toHaveBeenCalled())

    expect(onPrompt.mock.calls[0]?.[1]).toEqual(['D:\\work\\src\\app.ts'])
    expect(onPrompt.mock.calls[0]?.[2]).toEqual([{kind: 'knowledge_base', knowledge_base_id: 'docs'}])
    expect(instance.lastFrame()).toContain('附件 · src/app.ts')
    expect(instance.lastFrame()).toContain('引用 · @产品文档')
    expect(instance.lastFrame()).not.toContain('[@ src/app.ts ×]')
    expect(instance.lastFrame()).not.toContain('[@ 产品文档 ×]')
  })

  it('restores submitted attachments when prompt creation fails', async () => {
    const context = {navigation, messages: [], resources}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('提交失败') }}
    />)

    instance.stdin.write('@src')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('@src/app.ts'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[@ src/app.ts ×]'))
    instance.stdin.write('检查附件')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')

    await vi.waitFor(() => expect(instance.lastFrame()).toContain('提交失败'))
    expect(instance.lastFrame()).toContain('检查附件')
    expect(instance.lastFrame()).toContain('[@ src/app.ts ×]')
    expect(instance.lastFrame()).not.toContain('附件 · src/app.ts')
  })

  it('loads a dropped file path from terminal bracketed paste', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'provenact-ui-drop-'))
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
      expect(instance.lastFrame()).toContain('[@ dragged file.txt ×]')
      expect(instance.lastFrame()).not.toContain('已加载 1 个拖入文件')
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
    expect(instance.lastFrame()).toContain('[✦ review-code ×]')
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
    const checkpoints = [{
      run_id: 'run-completed-1', run_kind: 'agent' as const, status: 'succeeded' as const,
      prompt: '检查登录流程', generation: 2, workspace_change_count: 2,
      added_lines: 12, deleted_lines: 4,
      changed_paths: ['src/login.ts', 'src/login.test.ts'], is_current: true,
      created_at: '2026-07-31T08:30:00Z',
    }, {
      run_id: 'run-older', run_kind: 'agent' as const, status: 'succeeded' as const,
      prompt: '较早的任务', generation: 1, workspace_change_count: 0,
      added_lines: 0, deleted_lines: 0,
      changed_paths: [], is_current: false, created_at: '2026-07-31T07:30:00Z',
    }, {
      run_id: 'run-add-only', run_kind: 'agent' as const, status: 'succeeded' as const,
      prompt: '只新增代码', generation: 1, workspace_change_count: 1,
      added_lines: 7, deleted_lines: 0,
      changed_paths: ['src/new.ts'], is_current: false, created_at: '2026-07-31T07:20:00Z',
    }, {
      run_id: 'run-delete-only', run_kind: 'agent' as const, status: 'succeeded' as const,
      prompt: '只删除代码', generation: 1, workspace_change_count: 1,
      added_lines: 0, deleted_lines: 3,
      changed_paths: ['src/old.ts'], is_current: false, created_at: '2026-07-31T07:10:00Z',
    }]
    const revertInstance = render(
      <App
        initial={session} themeMode="dark" toolDetails={false}
        onProject={async () => home} onConversation={async () => session} onProfile={async () => session}
        onOpenRevert={async () => checkpoints} onRollback={onRollback}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    revertInstance.stdin.write('/revert')
    await new Promise((resolve) => setTimeout(resolve, 10))
    revertInstance.stdin.write('\r')
    await vi.waitFor(() => expect(revertInstance.lastFrame()).toContain('Rewind · 选择会话检查点'))
    expect(revertInstance.lastFrame()).toContain('检查登录流程')
    expect(revertInstance.lastFrame()).toContain('2 个文件变更')
    expect(revertInstance.lastFrame()).toContain('+12')
    expect(revertInstance.lastFrame()).toContain('-4')
    expect(revertInstance.lastFrame()).toContain('+7')
    expect(revertInstance.lastFrame()).toContain('-3')
    expect(revertInstance.lastFrame()).not.toContain('+0')
    expect(revertInstance.lastFrame()).not.toContain('-0')
    await new Promise((resolve) => setTimeout(resolve, 100))
    revertInstance.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(revertInstance.lastFrame()).toMatch(/❯ ○ .*较早的任务/u)
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(revertInstance.lastFrame()).toContain('Rewind · 确认恢复')
    expect(revertInstance.lastFrame()).toContain('恢复代码与会话')
    expect(revertInstance.lastFrame()).toContain('仅恢复会话')
    revertInstance.stdin.write('\u001b')
    await new Promise((resolve) => setTimeout(resolve, 100))
    expect(revertInstance.lastFrame()).toMatch(/❯ ○ .*较早的任务/u)
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    revertInstance.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    revertInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(onRollback).toHaveBeenCalledWith('run-older', 'context')
  })

  it('restores questions, tool history, and answers in one clean timeline', () => {
    const context = {
      navigation, messages: [userMessage, completedAssistant],
      events: {'run-completed-1': [toolEvent]},
    }
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    const frame = instance.lastFrame() ?? ''

    expect(frame).toContain('检查登录流程')
    expect(frame).toContain('✓ 读取文本文件')
    expect(frame).toContain('第一轮任务已经完成')
    expect(frame).not.toContain('ProvenAct')
    expect(frame.match(/检查登录流程/gu)).toHaveLength(1)
    expect(frame.indexOf('检查登录流程')).toBeLessThan(frame.indexOf('✓ 读取文本文件'))
    expect(frame.indexOf('✓ 读取文本文件')).toBeLessThan(frame.indexOf('第一轮任务已经完成'))
  })

  it('keeps a visible canceled status for manual shell runs', () => {
    const runId = 'manual-shell-canceled'
    const messages: Message[] = [{
      ...userMessage, id: 'shell-user', content: '!Start-Sleep -Seconds 60',
      run_id: runId, run_status: 'canceled', run_kind: 'manual_shell',
    }, {
      ...completedAssistant, id: 'shell-assistant', content: '',
      run_id: runId, run_status: 'canceled', run_kind: 'manual_shell',
    }]
    const canceled: RunEvent = {
      ...toolEvent, id: 10, event_type: 'done', status: 'canceled',
      title: '运行已取消', detail: '', tool: null,
    }
    const instance = render(<Transcript
      items={messageItems(messages, {[runId]: [canceled]})}
      theme={createTheme('dark')} details={false}
    />)

    expect(instance.lastFrame()).toContain('运行已取消')
  })

  it('does not duplicate messages after returning home and reopening a session', async () => {
    const session = {navigation, messages: [userMessage, completedAssistant]}
    const home = {navigation: {...navigation, conversation: undefined}, messages: []}
    const collection = {
      kind: 'conversation' as const,
      active: [{id: navigation.conversation!.id, label: navigation.conversation!.title, description: '未归档', current: false}],
      archived: [],
    }
    const instance = render(
      <App
        initial={session} themeMode="dark" toolDetails={false}
        onProject={async () => home} onConversation={async () => session} onProfile={async () => session}
        onHome={async () => home} onPrompt={async () => { throw new Error('not called') }}
        onOpenCollection={async () => ({data: collection, context: home})}
        onCollectionAction={async () => ({data: collection, context: home})}
      />,
    )

    instance.stdin.write('/home')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('/home'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).not.toContain('检查登录流程'))
    instance.stdin.write('/session')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('/session'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('会话管理'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect((instance.lastFrame() ?? '').match(/检查登录流程/gu)).toHaveLength(1))
  })

  it('keeps Ctrl+O out of the draft and shows the conversation hint', async () => {
    const context = {navigation, messages: []}
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )

    expect(instance.lastFrame()).toContain('Ctrl+O 展开工具详情')
    instance.stdin.write('draft')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('draft'))
    instance.stdin.write('\u000f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Ctrl+O 折叠工具详情'))
    expect(instance.lastFrame()).not.toContain('drafto')
    instance.stdin.write('x')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('draftx'))
  })

  it('toggles every tool detail with Ctrl+O while a run is active', async () => {
    const context = {navigation, messages: []}
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      onUpdate({runId: 'run-live', cursor: 9, text: '', status: 'running', activity: '继续运行', event: toolEvent})
      return new Promise<never>(() => undefined)
    })
    const instance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={onPrompt}
      />,
    )

    instance.stdin.write('运行测试')
    await new Promise((resolve) => setTimeout(resolve, 10))
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).not.toContain('参数 ·')
    instance.stdin.write('\u000f')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('参数 · 路径: src/app.ts')
    instance.stdin.write('\u000f')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).not.toContain('参数 ·')
  })

  it('keeps the welcome panel concise on narrow terminals', () => {
    const instance = render(<WelcomePanel navigation={navigation} theme={createTheme('dark')} narrow />)

    expect(instance.lastFrame()).toContain('准备就绪')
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
    expect(instance.lastFrame()).toContain('运行 Shell 命令')
    instance.stdin.write('1')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(onDecision).toHaveBeenCalledWith('once')
  })

  it('selects approval decisions with arrow keys and Enter', async () => {
    const onDecision = vi.fn()
    const instance = render(
      <ApprovalPrompt
        theme={createTheme('dark')}
        approval={{
          id: 'approval-2', call_id: 'call-2', tool_name: 'shell', status: 'pending', decision: '',
          reason: '需要运行验证', risk_types: ['process'], targets: [], command: 'npm test',
          cwd: 'D:\\work', permission_requests: [], plan_hash: '', policy_hash: '',
          can_grant_conversation: true,
        }}
        onDecision={onDecision}
      />,
    )

    instance.stdin.write('\u001b[B')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(instance.lastFrame()).toContain('❯ 本对话允许')
    instance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(onDecision).toHaveBeenCalledWith('conversation')
  })

  it('re-renders all tool details without duplicating the timeline', () => {
    const items = [{kind: 'event' as const, id: 'event-9', event: toolEvent}]
    const theme = createTheme('dark')
    const instance = render(<Transcript items={items} theme={theme} details={false} />)

    expect(instance.lastFrame()).toContain('✓ 读取文本文件 · 读取 src/app.ts · 1.2s')
    expect(instance.lastFrame()).not.toContain('参数 ·')
    instance.rerender(<Transcript items={items} theme={theme} details />)
    expect(instance.lastFrame()).toContain('参数 · 路径: src/app.ts')
    instance.rerender(<Transcript items={items} theme={theme} details={false} />)
    expect(instance.lastFrame()).not.toContain('参数 ·')
  })

  it('uses the event title and failure marker for failed tools', () => {
    const failedEvent: RunEvent = {
      ...toolEvent, status: 'failed', title: '编辑文件',
      tool: {...toolEvent.tool!, tool_name: 'edit_file', display_name: 'edit_file', status: 'error', error: '修改失败'},
    }
    const instance = render(
      <Transcript items={[{kind: 'event', id: 'failed-tool', event: failedEvent}]} theme={createTheme('dark')} details />,
    )

    expect(instance.lastFrame()).toContain('× 编辑文件')
    expect(instance.lastFrame()).toContain('错误 · 修改失败')
    expect(instance.lastFrame()).not.toContain('✓ edit_file')
  })
})
