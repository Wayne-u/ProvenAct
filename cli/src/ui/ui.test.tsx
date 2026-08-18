import {Box, Text} from 'ink'
import {render} from 'ink-testing-library'
import {mkdtemp, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {describe, expect, it, vi} from 'vitest'

import type {Message, RunEvent, RuntimeTask, ToolApproval} from '../domain/chat.js'
import type {FollowUp} from '../domain/followUps.js'
import {ApiError} from '../core/api.js'
import {App} from './App.js'
import {ApprovalPrompt} from './ApprovalPrompt.js'
import {CommandMenu, commandsForSkills} from './CommandMenu.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {Transcript} from './Transcript.js'
import {TranscriptViewport} from './TranscriptViewport.js'
import {createTheme} from './theme.js'
import {WelcomePanel} from './WelcomePanel.js'
import {ManagementPanel} from './ManagementPanel.js'
import {CollectionPicker} from './CollectionPicker.js'
import {StatusBar} from './StatusBar.js'
import {LiveProcessBar} from './LiveProcessBar.js'
import {messageItems} from './appTimeline.js'
import type {PreferenceContext} from './preferences.js'
import type {ApprovalResolution, FollowUpActions} from './AppContracts.js'
import {completedAssistant, navigation, preferenceContext, resources, skill, toolEvent, userMessage} from './testFixtures.js'

const queuedFollowUp: FollowUp = {
  id: 'followup-1', conversation_id: 'conversation-1', branch_id: 'branch-1',
  mode: 'queue', status: 'pending', content: '下一步', composer_text: '下一步', mentions: [], references: [],
  model_profile_id: 'profile-1', thinking_effort: 'medium', permission_mode: 'ask',
  agent_mode: 'default', requested_skill: null, skill_arguments: '',
  target_run_id: null, promoted_run_id: null, attachments: [],
  created_at: '2026-08-03T00:00:00Z', updated_at: '2026-08-03T00:00:00Z',
}

function queueActions(context: {navigation: typeof navigation; messages: Message[]}, overrides: Partial<FollowUpActions> = {}): FollowUpActions {
  return {
    list: async () => [], enqueue: async () => queuedFollowUp,
    beginEdit: async () => ({...queuedFollowUp, status: 'editing'}),
    update: async (_id, input) => ({...queuedFollowUp, composer_text: input.composerText}),
    cancelEdit: async () => queuedFollowUp, remove: async () => undefined,
    steer: async () => ({...queuedFollowUp, mode: 'steer'}), refresh: async () => context,
    ...overrides,
  }
}

describe('terminal UI', () => {
  it('opens current-conversation background tasks and confirms stopping from details', async () => {
    const task: RuntimeTask = {
      id: 'task-1', run_id: 'run-1', call_id: 'call-1', kind: 'detached_service', status: 'running',
      command: 'npm run dev', cwd: 'D:\\work', effect: 'mutating', pid: 13136, shell_version: '7.5.2',
      exit_code: null, elapsed_ms: 29_113_200, timed_out: false, artifact_available: true, error: '',
      notification_run_id: null, notification_consumed_at: null,
      created_at: '2026-08-02T07:00:00Z', started_at: '2026-08-02T07:00:01Z', finished_at: null,
    }
    const context = {navigation, messages: [userMessage]}
    const tasks = Array.from({length: 6}, (_, index) => ({
      ...task, id: `task-${index + 1}`, call_id: `call-${index + 1}`, command: index ? `npm run worker:${index}` : task.command,
    }))
    const onTasks = vi.fn(async () => tasks)
    const onTaskOutput = vi.fn(async () => ({
      content: 'server listening on 3000', start: 0, end: 24, total_bytes: 24,
      has_more_before: false, status: 'running' as const,
    }))
    const onStopTask = vi.fn(async () => ({
      ...task, status: 'canceled' as const, error: '后台任务已停止', finished_at: '2026-08-02T07:00:05Z',
    }))
    const onScrollMode = vi.fn((mode: 'off' | 'alternate' | 'mouse') => mode)
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onTasks={onTasks} onTaskOutput={onTaskOutput} onStopTask={onStopTask}
      mouseScroll onScrollMode={onScrollMode}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('\x02')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('仅显示当前会话'))
    expect(instance.lastFrame()).toContain('npm run dev')
    expect(instance.lastFrame()).toContain('1/6')
    expect(instance.lastFrame()).toContain('┃')
    expect((instance.lastFrame()?.match(/╭/gu) ?? []).length).toBeGreaterThan(1)
    expect(instance.lastFrame()).toContain('29113 秒')
    expect(instance.lastFrame()).not.toContain('29113.2 秒')
    expect(onScrollMode).toHaveBeenLastCalledWith('alternate')
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('server listening on 3000'))
    expect(onTaskOutput).toHaveBeenCalledWith('task-1', undefined)
    instance.stdin.write('s')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Enter 确认'))
    expect(onStopTask).not.toHaveBeenCalled()
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(onStopTask).toHaveBeenCalledWith('task-1'))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('已停止'))
    expect(instance.lastFrame()).toContain('等待通知模型')
    instance.stdin.write('\x02')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令'))
    expect(onScrollMode).toHaveBeenLastCalledWith('mouse')
    expect(instance.lastFrame()).toContain('检查登录流程')
    instance.unmount()
  })

  it('keeps slash commands responsive and queues a second submission with the visible settings', async () => {
    const contextBudget = {
      context_window: 200_000, input_limit: 180_000, used_tokens: 12_000,
      model_visible_tokens: 15_000, remaining_tokens: 165_000, active_run_id: null,
      generation_id: 'generation-1', context_epoch: 0, compaction_trigger_tokens: 145_000,
      compaction_target_tokens: 54_000, compaction_trigger_ratio: 81, compaction_target_ratio: 30,
      system_tokens: 2_000, semantic_tokens: 3_000, dialogue_tokens: 7_000,
      historical_tool_context_tokens: 0, tool_schema_tokens: 2_000, skill_catalog_tokens: 800,
      active_skill_tokens: 200, active_tool_context_tokens: 0,
    }
    const context = {navigation, messages: [], contextBudget, followUps: []}
    const enqueue = vi.fn(async () => ({...queuedFollowUp, content: '第二条', composer_text: '第二条'}))
    const steer = vi.fn(async () => ({...queuedFollowUp, mode: 'steer' as const, content: '第二条', composer_text: '第二条'}))
    const onPrompt = vi.fn(async (_value: string, _files: string[], _references: unknown[], onUpdate: (state: unknown) => void) => {
      onUpdate({runId: 'active-run', cursor: 1, text: '', status: 'running', activity: '正在生成回答', contextUsedTokens: 90_000, generationId: 'generation-1'})
      return new Promise<never>(() => undefined)
    })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {enqueue, steer})}
      onPrompt={onPrompt}
    />)

    instance.stdin.write('第一条')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 第一条'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Context 50% used'))
    instance.stdin.write('/')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('/help  查看快捷键与全部命令'))
    instance.stdin.write('\x03')
    await vi.waitFor(() => expect(instance.lastFrame()).not.toContain('› /'))
    instance.stdin.write('第二条')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 第二条'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↳ 待处理 · 第二条'))
    expect(instance.lastFrame()).toContain('待处理槽位已占用')
    expect(instance.lastFrame()).toContain('[Alt+G 引导]  [Alt+E 编辑]  [Alt+D 删除]')
    expect(instance.lastFrame()?.split('\n').find((line) => line.includes('↳ 待处理'))).toMatch(/^\s*│.*│$/u)
    expect(enqueue).toHaveBeenCalledWith(expect.objectContaining({
      content: '第二条', composerText: '第二条', profileId: 'profile-1',
      thinkingEffort: 'medium', permissionMode: 'ask',
    }))
    instance.stdin.write('\u001bg')
    await vi.waitFor(() => expect(steer).toHaveBeenCalledWith('followup-1', 'active-run', 'generation-1'))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('引导等待生效 · 第二条'))
    expect(onPrompt).toHaveBeenCalledTimes(1)
    instance.unmount()
  })

  it('joins a run started by the web client and queues the original skill request', async () => {
    const activeContext = {navigation, messages: [], followUps: [], activeRunId: 'web-run'}
    const queued = {
      ...queuedFollowUp, content: '审查仓库', composer_text: '审查仓库',
      requested_skill: 'review-code', skill_arguments: '审查仓库',
    }
    const enqueue = vi.fn(async () => queued)
    const refresh = vi.fn(async () => activeContext)
    const onPrompt = vi.fn(async () => {
      throw new ApiError('当前会话已有运行中的任务', 409, 'run_already_active')
    })
    const onResume = vi.fn(async (_runId, onUpdate) => {
      onUpdate({runId: 'web-run', cursor: 0, text: '', status: 'running', activity: '正在执行 Web 运行', generationId: 'web-generation'})
      return new Promise<never>(() => undefined)
    })
    const context = {navigation, messages: [], skills: [skill], followUps: []}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(activeContext, {enqueue, refresh})}
      onPrompt={onPrompt} onResume={onResume}
    />)

    instance.stdin.write('/review-code')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('/review-code'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[✦ review-code ×]'))
    instance.stdin.write('审查仓库')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('审查仓库'))
    instance.stdin.write('\r')

    await vi.waitFor(() => expect(enqueue).toHaveBeenCalledWith(expect.objectContaining({
      content: '审查仓库', requestedSkill: 'review-code', agentMode: 'default',
    })))
    await vi.waitFor(() => expect(onResume).toHaveBeenCalledWith('web-run', expect.any(Function), expect.any(Function)))
    expect(instance.lastFrame()).toContain('正在执行 Web 运行')
    expect(instance.lastFrame()).toContain('待处理 · 审查仓库')
    expect(onPrompt).toHaveBeenCalledWith(
      '审查仓库', [], [], expect.any(Function), expect.any(Function), 'review-code',
    )
    instance.unmount()
  })

  it('releases the follow-up slot only after guidance is applied by the run', async () => {
    const context = {navigation, messages: [], followUps: []}
    const list = vi.fn(async () => [])
    let emit!: (state: unknown) => void
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      emit = onUpdate
      onUpdate({runId: 'run-live', cursor: 1, text: '', progressText: '', status: 'running', activity: '运行中', generationId: 'generation-live'})
      return new Promise<never>(() => undefined)
    })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {list})} onPrompt={onPrompt}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('◐ 运行中'))
    instance.stdin.write('下一步')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 下一步'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↳ 待处理'))
    emit({
      runId: 'run-live', cursor: 2, text: '', progressText: '', status: 'succeeded', activity: '已应用用户引导',
      generationId: 'generation-live',
      event: {...toolEvent, id: 2, event_type: 'guidance_applied', status: 'succeeded', title: '已应用用户引导', detail: '下一步', tool: null},
    })

    await vi.waitFor(() => expect(list).toHaveBeenCalled())
    await vi.waitFor(() => expect(instance.lastFrame()).not.toContain('↳ 待处理'))
    expect(instance.lastFrame()).toContain('引导 下一步')
    expect(instance.lastFrame()).not.toContain('↪')
    instance.unmount()
  })

  it('keeps background-task navigation independent from the native conversation history', async () => {
    const messages = Array.from({length: 10}, (_, index) => ({
      ...userMessage, id: `task-modal-history-${index}`, content: `任务弹窗历史 ${index}`,
    }))
    const context = {navigation, messages}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onTasks={async () => []}
      onTaskOutput={async () => { throw new Error('not called') }}
      onStopTask={async () => { throw new Error('not called') }}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('\x02')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('当前会话没有后台任务'))
    instance.stdin.write('\u001b[A')
    instance.stdin.write('\x02')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令'))
    instance.unmount()
  })

  it('keeps the draft when the single follow-up slot rejects it', async () => {
    const context = {navigation, messages: [], followUps: []}
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      onUpdate({runId: 'run-live', cursor: 1, text: '', status: 'running', activity: '运行中', generationId: 'generation-live'})
      return new Promise<never>(() => undefined)
    })
    const enqueue = vi.fn(async () => { throw new Error('当前已有一条排队或引导消息，请等待处理完成') })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {enqueue})} onPrompt={onPrompt}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('◐ 运行中'))
    instance.stdin.write('第四条')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 第四条'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('当前已有一条排队或引导消息'))
    expect(instance.lastFrame()).toContain('› 第四条')
    instance.unmount()
  })

  it('recalls a queued message for editing and retains its stored attachments', async () => {
    const stored = {
      ...queuedFollowUp,
      attachments: [{id: 'attachment-1', ordinal: 1, display_name: 'old.txt', mime_type: 'text/plain', size_bytes: 3, is_image: false}],
      references: [{kind: 'workspace_path' as const, path: 'src'}],
    }
    const editing = {...stored, status: 'editing' as const}
    const context = {navigation, messages: [], followUps: [stored]}
    const beginEdit = vi.fn(async () => editing)
    const update = vi.fn(async (_id: string, input: Parameters<FollowUpActions['update']>[1]) => ({
      ...stored, composer_text: input.composerText, content: input.content,
    }))
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {list: async () => [stored], beginEdit, update})}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[Alt+E 编辑]'))
    instance.stdin.write('\u001be')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('编辑排队消息 · Ctrl+X 取消编辑'))
    expect(instance.lastFrame()).toContain('old.txt')
    instance.stdin.write('修')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 下一步修'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(update).toHaveBeenCalled())
    expect(update).toHaveBeenCalledWith('followup-1', expect.objectContaining({
      composerText: '下一步修', content: '下一步修', references: stored.references,
      retainedAttachments: stored.attachments,
    }))
    expect(beginEdit).toHaveBeenCalledWith('followup-1')
    instance.unmount()
  })

  it('deletes a pending message from its inline actions', async () => {
    const context = {navigation, messages: [], followUps: [queuedFollowUp]}
    const remove = vi.fn(async () => undefined)
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {remove})}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[Alt+D 删除]'))
    instance.stdin.write('\u001bd')
    await vi.waitFor(() => expect(remove).toHaveBeenCalledWith('followup-1'))
    await vi.waitFor(() => expect(instance.lastFrame()).not.toContain('↳ 待处理'))
    instance.unmount()
  })

  it('guides the current pending message directly with Alt+G', async () => {
    const context = {navigation, messages: [], followUps: []}
    const steer = vi.fn(async () => ({...queuedFollowUp, mode: 'steer' as const}))
    const enqueue = vi.fn(async () => queuedFollowUp)
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      onUpdate({runId: 'run-live', cursor: 1, text: '', status: 'running', activity: '运行中', generationId: 'generation-live'})
      return new Promise<never>(() => undefined)
    })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {enqueue, list: async () => [queuedFollowUp], steer})}
      onPrompt={onPrompt}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('◐ 运行中'))
    instance.stdin.write('下一步')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 下一步'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↳ 待处理 · 下一步'))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('[Alt+G 引导]'))
    expect(instance.lastFrame()).toContain('› 开始')
    instance.stdin.write('\u001b[103;3u')
    await vi.waitFor(() => expect(steer).toHaveBeenCalledWith('followup-1', 'run-live', 'generation-live'))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('引导等待生效'))
    instance.unmount()
  })

  it('keeps queue input available during approval and lets guidance supersede it', async () => {
    const approval: ToolApproval = {
      id: 'approval-live', call_id: 'call-live', tool_name: 'shell', status: 'pending', decision: '',
      reason: '需要运行测试', risk_types: ['process'], targets: ['npm test'], command: 'npm test', cwd: 'D:\\work',
      permission_requests: [], plan_hash: 'plan', policy_hash: 'policy', can_grant_conversation: true,
    }
    const context = {navigation, messages: [], followUps: []}
    const steer = vi.fn(async () => ({...queuedFollowUp, mode: 'steer' as const}))
    const enqueue = vi.fn(async () => queuedFollowUp)
    let resolution: ApprovalResolution | undefined
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate, onApproval) => {
      onUpdate({runId: 'run-approval', cursor: 1, text: '', status: 'awaiting_approval', activity: '等待批准', generationId: 'generation-approval'})
      resolution = await onApproval(approval)
      return new Promise<never>(() => undefined)
    })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {enqueue, list: async () => [queuedFollowUp], steer})}
      onPrompt={onPrompt}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('需要运行测试'))
    expect(instance.lastFrame()).toContain('当前：批准选项')
    instance.stdin.write('\t')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('当前：排队输入'))
    instance.stdin.write('下一步')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 下一步'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↳ 待处理 · 下一步'))
    instance.stdin.write('\u001b[103;3u')
    await vi.waitFor(() => expect(resolution).toBe('superseded'))
    expect(steer).toHaveBeenCalledWith('followup-1', 'run-approval', 'generation-approval')
    instance.unmount()
  })

  it('cancels immediately with Ctrl+C even while approval has focus', async () => {
    const approval: ToolApproval = {
      id: 'approval-cancel', call_id: 'call-cancel', tool_name: 'shell', status: 'pending', decision: '',
      reason: '等待批准', risk_types: ['process'], targets: ['npm test'], command: 'npm test', cwd: 'D:\\work',
      permission_requests: [], plan_hash: 'plan', policy_hash: 'policy', can_grant_conversation: true,
    }
    const context = {navigation, messages: []}
    let emit!: (state: unknown) => void
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate, onApproval) => {
      emit = onUpdate
      onUpdate({runId: 'run-cancel', cursor: 1, text: '', progressText: '', status: 'awaiting_approval', activity: '等待批准', generationId: 'generation-cancel'})
      await onApproval(approval)
      return new Promise<never>(() => undefined)
    })
    const onCancel = vi.fn(async () => undefined)
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={onPrompt} onCancel={onCancel}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('等待批准'))
    instance.stdin.write('\x03')
    await vi.waitFor(() => expect(onCancel).toHaveBeenCalledWith('run-cancel'))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('正在取消运行…'))
    emit({
      runId: 'run-cancel', cursor: 2, text: '', progressText: '', status: 'canceled', activity: '运行已取消', generationId: 'generation-cancel',
      event: {...toolEvent, id: 2, event_type: 'done', status: 'canceled', title: '运行已取消', detail: '', tool: null},
    })
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('运行已取消'))
    expect(instance.lastFrame()).not.toContain('正在取消运行…')
    instance.unmount()
  })

  it('sends chat input as guidance immediately with Alt+G without reusing Ctrl+Enter', async () => {
    const context = {navigation, messages: [], followUps: []}
    const enqueue = vi.fn(async () => ({...queuedFollowUp, content: '直接引导', composer_text: '直接引导'}))
    const steer = vi.fn(async () => ({...queuedFollowUp, mode: 'steer' as const, content: '直接引导'}))
    const onPrompt = vi.fn(async (_value, _files, _references, onUpdate) => {
      onUpdate({runId: 'run-guide', cursor: 1, text: '', progressText: '', status: 'running', activity: '运行中', generationId: 'generation-guide'})
      return new Promise<never>(() => undefined)
    })
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {enqueue, steer})} onPrompt={onPrompt}
    />)

    instance.stdin.write('开始')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 开始'))
    instance.stdin.write('\r')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Alt+G 引导'))
    instance.stdin.write('直接引导')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 直接引导'))
    instance.stdin.write('\u001b[13;5u')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(enqueue).not.toHaveBeenCalled()
    expect(steer).not.toHaveBeenCalled()
    expect(instance.lastFrame()).toContain('› 直接引导')
    instance.stdin.write('\u001b[103;3u')

    await vi.waitFor(() => expect(enqueue).toHaveBeenCalledWith(expect.objectContaining({content: '直接引导'})))
    await vi.waitFor(() => expect(steer).toHaveBeenCalledWith('followup-1', 'run-guide', 'generation-guide'))
    expect(onPrompt).toHaveBeenCalledTimes(1)
    expect(instance.lastFrame()).toContain('引导等待生效 · 下一步')
    instance.unmount()
  })

  it('detects server promotion and resumes the promoted run', async () => {
    const promoted = {...navigation, conversation: navigation.conversation}
    const promotedContext = {navigation: promoted, messages: [], followUps: [], activeRunId: 'run-promoted'}
    const list = vi.fn(async () => [])
    const refresh = vi.fn(async () => promotedContext)
    const onResume = vi.fn(async (_runId, onUpdate) => {
      onUpdate({runId: 'run-promoted', cursor: 0, text: '', status: 'running', activity: '接续排队消息', generationId: 'generation-promoted'})
      return new Promise<never>(() => undefined)
    })
    const context = {navigation, messages: [], followUps: [queuedFollowUp]}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      followUpActions={queueActions(context, {list, refresh})}
      onResume={onResume} onPrompt={async () => { throw new Error('not called') }}
    />)

    await vi.waitFor(() => expect(refresh).toHaveBeenCalled(), {timeout: 2000})
    await vi.waitFor(() => expect(onResume).toHaveBeenCalledWith(
      'run-promoted', expect.any(Function), expect.any(Function),
    ), {timeout: 2000})
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('接续排队消息'), {timeout: 2000})
    expect(list).toHaveBeenCalled()
    instance.unmount()
  })

  it('enters unrestricted shell mode and streams user command output', async () => {
    const context = {navigation, messages: []}
    const shellEvent: RunEvent = {
      ...toolEvent,
      event_type: 'manual_shell_progress',
      status: 'running',
      detail: 'shell-output',
      tool: {
        ...toolEvent.tool!,
        tool_name: 'shell',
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
    expect(instance.lastFrame()).not.toContain('shell-output')
    instance.stdin.write('\x0f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Ctrl+O 详情'))
    instance.stdin.write('\x0f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('状态 · 完成'))
    expect(instance.lastFrame()).toContain('shell-output')
    instance.stdin.write('\x0f')
    instance.stdin.write('\x03')
    await vi.waitFor(() => expect(onCancel).toHaveBeenCalledWith('shell-run'))
    expect(instance.lastFrame()).toContain('正在取消运行…')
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
    expect(instance.lastFrame()).toContain('› 输入消息')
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

  it('supports legacy and enhanced arrow sequences in inline menus', async () => {
    const context = {navigation, messages: []}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('/')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('❯ /help'))
    instance.stdin.write('\u001b[B')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('❯ /new'))
    instance.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('❯ /help'))
    instance.stdin.write('\u001b[1;1:1B')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('❯ /new'))
    instance.stdin.write('\u001b[1;1:3B')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('❯ /new')
    expect(instance.lastFrame()).not.toContain('❯ /clear')
    instance.stdin.write('\u001b[<65;10;5M\u001b[<64;10;5M')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('❯ /new')
    expect(instance.lastFrame()).not.toContain('[<')
    instance.unmount()
  })

  it('reopens the slash command menu after it was dismissed once', async () => {
    const context = {navigation, messages: []}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('/')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↑↓ 选择 · Enter 执行'))
    instance.stdin.write('\u001b')
    await vi.waitFor(() => expect(instance.lastFrame()).not.toContain('↑↓ 选择 · Enter 执行'))
    instance.stdin.write('\x7f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 输入消息'))
    instance.stdin.write('/')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('↑↓ 选择 · Enter 执行'))
  })

  it('keeps every slash command row to one terminal line', () => {
    const longSkill = {...skill, description: `开头\n${'很长的说明'.repeat(80)}\n结尾标记`}
    const commands = commandsForSkills([longSkill]).filter((item) => item.skill)
    const instance = render(
      <CommandMenu commands={commands} selected={0} theme={createTheme('dark')} />,
      {columns: 64},
    )

    expect(instance.lastFrame()).toContain('/review-code')
    expect(commands[0]?.description).not.toContain('\n')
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

  it('coalesces rapid Shift+Tab presses instead of dropping them', async () => {
    const context = {navigation, messages: []}
    const planConversation = {...navigation.conversation!, agent_mode: 'plan' as const}
    const planNavigation = {...navigation, conversation: planConversation, conversations: [planConversation]}
    const requests: {value: string; resolve: (context: PreferenceContext) => void}[] = []
    const onPreference = vi.fn((_kind: string, value: string) => new Promise<PreferenceContext>((resolve) => {
      requests.push({value, resolve})
    }))
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPreference={onPreference} onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('\u001b[Z')
    instance.stdin.write('\u001b[Z')
    await vi.waitFor(() => expect(onPreference).toHaveBeenCalledTimes(1))
    expect(requests[0]?.value).toBe('plan')
    expect(instance.lastFrame()).toContain('Build ·')
    requests[0]!.resolve(preferenceContext(planNavigation))
    await vi.waitFor(() => expect(onPreference).toHaveBeenCalledTimes(2))
    expect(requests[1]?.value).toBe('default')
    requests[1]!.resolve(preferenceContext(navigation))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Build ·'))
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
    const context = {navigation, messages: [], resources, skills: [skill]}
    const fileInstance = render(
      <App
        initial={context} themeMode="dark" toolDetails={false}
        onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
        onPrompt={async () => { throw new Error('not called') }}
      />,
    )
    fileInstance.stdin.write('/review-code')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('/review-code'))
    fileInstance.stdin.write('\r')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('[✦ review-code ×]'))
    fileInstance.stdin.write('@src')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('@src/app.ts')
    fileInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('[@ src/app.ts ×]')
    expect(fileInstance.lastFrame()).toContain('Tab 选择上下文')
    expect(fileInstance.lastFrame()).not.toContain('待发送 ·')
    fileInstance.stdin.write('@产品')
    await new Promise((resolve) => setTimeout(resolve, 10))
    fileInstance.stdin.write('\r')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(fileInstance.lastFrame()).toContain('[@ 产品文档 ×]')
    fileInstance.stdin.write('正文')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('› 正文'))
    fileInstance.stdin.write('\t')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('上下文选择 · ←→ 切换'))
    fileInstance.stdin.write('\x7f')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).not.toContain('[@ 产品文档 ×]'))
    expect(fileInstance.lastFrame()).toContain('[✦ review-code ×]')
    expect(fileInstance.lastFrame()).toContain('[@ src/app.ts ×]')
    expect(fileInstance.lastFrame()).toContain('› 正文')
    fileInstance.stdin.write('\u001b[C')
    await new Promise((resolve) => setTimeout(resolve, 10))
    fileInstance.stdin.write('\u001b[3~')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).not.toContain('[✦ review-code ×]'))
    expect(fileInstance.lastFrame()).toContain('[@ src/app.ts ×]')
    expect(fileInstance.lastFrame()).toContain('› 正文')
    fileInstance.stdin.write('\t')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('Tab 选择上下文'))
    fileInstance.stdin.write('继续')
    await vi.waitFor(() => expect(fileInstance.lastFrame()).toContain('› 正文继续'))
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

  it('renders sent user messages like the compact composer', () => {
    const instance = render(<Transcript
      items={[{kind: 'message', id: 'sent-user', message: userMessage, mode: 'default'}]}
      theme={createTheme('dark')} details={false}
    />)
    const frame = instance.lastFrame() ?? ''

    expect(frame).toContain('› 检查登录流程')
    expect(frame).toContain('─')
    expect(frame).not.toContain('│')
  })

  it('navigates prompt history and restores the unfinished draft', async () => {
    const historical = {...userMessage, content: '之前的问题'}
    const context = {navigation, messages: [historical, completedAssistant]}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('尚未发送的草稿')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 尚未发送的草稿'))
    instance.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(instance.lastFrame()?.match(/之前的问题/gu)).toHaveLength(2))
    instance.stdin.write('\u001b[B')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('› 尚未发送的草稿'))
    expect(instance.lastFrame()?.match(/之前的问题/gu)).toHaveLength(1)
  })

  it('handles consecutive history keys without waiting for a render', async () => {
    const first = {...userMessage, id: 'history-first', content: '第一条历史'}
    const second = {...userMessage, id: 'history-second', content: '第二条历史'}
    const context = {navigation, messages: [first, second, completedAssistant]}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('\u001b[A')
    instance.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(instance.lastFrame()?.match(/第一条历史/gu)).toHaveLength(2))
    expect(instance.lastFrame()?.match(/第二条历史/gu)).toHaveLength(1)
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

  it('expands User Shell metadata before its detailed output', () => {
    const event: RunEvent = {
      ...toolEvent, event_type: 'manual_shell_finished', title: 'Shell 命令退出码 0', detail: '完整 Shell 输出',
      tool: {
        ...toolEvent.tool!, tool_name: 'shell', display_name: 'User Shell', summary: 'Shell 命令退出码 0',
        parameters: [{label: '命令', value: 'Get-Date'}, {label: '工作目录', value: 'D:\\work'}],
        results: [{label: '退出码', value: '0'}, {label: '耗时', value: '0.2 秒'}],
      },
    }
    const items = [{kind: 'event' as const, id: 'manual-shell', event}]
    const theme = createTheme('dark')
    const instance = render(<Transcript items={items} theme={theme} details={false} />)

    expect(instance.lastFrame()).toContain('! Get-Date')
    expect(instance.lastFrame()).not.toContain('参数 ·')
    expect(instance.lastFrame()).not.toContain('完整 Shell 输出')
    instance.rerender(<Transcript items={items} theme={theme} details />)
    expect(instance.lastFrame()).toContain('Get-Date')
    expect(instance.lastFrame()).toContain('0')
    expect(instance.lastFrame()).not.toContain('工作目录')
    expect(instance.lastFrame()).not.toContain('完整 Shell 输出')
  })

  it('keeps the conversation viewport scrolled when tool details expand', async () => {
    const history = Array.from({length: 8}, (_, index) => ({
      kind: 'message' as const, id: `history-${index}`,
      message: {...userMessage, id: `history-${index}`, content: `历史消息 ${index}`}, mode: 'default' as const,
    }))
    const items = [...history, {kind: 'event' as const, id: 'viewport-tool', event: toolEvent}]
    const theme = createTheme('dark')
    const view = (details: boolean) => <Box height={8} flexDirection="column">
      <TranscriptViewport items={items} theme={theme} details={details} />
    </Box>
    const instance = render(view(false))

    await new Promise((resolve) => setTimeout(resolve, 20))
    instance.stdin.write('\u001b[5~')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('PgUp/PgDn · 历史'))
    instance.rerender(view(true))
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('PgUp/PgDn · 历史'))
    expect(instance.lastFrame()).not.toContain('结果 ·')
  })

  it('scrolls the conversation viewport from alternate-screen wheel input', async () => {
    const items = Array.from({length: 10}, (_, index) => ({
      kind: 'message' as const, id: `wheel-${index}`,
      message: {...userMessage, id: `wheel-${index}`, content: `滚轮历史 ${index}`}, mode: 'default' as const,
    }))
    const instance = render(<Box height={8} flexDirection="column">
      <TranscriptViewport items={items} theme={createTheme('dark')} details={false} alternateScroll />
    </Box>)

    await new Promise((resolve) => setTimeout(resolve, 20))
    instance.stdin.write('\u001b[A')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('滚轮/拖动/PgUp/PgDn · 历史'))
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

    expect(instance.lastFrame()).toContain('Ctrl+O 摘要')
    const shortcutLine = instance.lastFrame()?.split('\n').find((line) => line.includes('Ctrl+O')) ?? ''
    expect(shortcutLine).toContain('Ctrl+B 后台')
    expect(shortcutLine).toContain('Ctrl+E 多行')
    expect(shortcutLine).toContain('Ctrl+P 切换')
    instance.stdin.write('draft')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('draft'))
    instance.stdin.write('\u000f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Ctrl+O 详情'))
    expect(instance.lastFrame()).not.toContain('drafto')
    instance.stdin.write('x')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('draftx'))
    instance.stdin.write('\u000f')
    await vi.waitFor(() => expect(instance.lastFrame()).toContain('Ctrl+O 摘要'))
    expect(instance.lastFrame()).toContain('draftx')
    expect(instance.lastFrame()).not.toContain('draftxo')
  })

  it('keeps terminal mouse control sequences out of the composer', async () => {
    const context = {navigation, messages: []}
    const instance = render(<App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />)

    instance.stdin.write('\u001b[<0;86;20M')
    instance.stdin.write('\u001b[<16;64;28M\u001b[<0;57;30m')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('输入消息，@ 添加上下文，/ 使用命令')
    expect(instance.lastFrame()).not.toContain('[<')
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
    expect(instance.lastFrame()).toContain('src/app.ts')
    instance.stdin.write('\u000f')
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(instance.lastFrame()).toContain('状态 · 完成')
    expect(instance.lastFrame()).toContain('路径 · src/app.ts')
    expect(instance.lastFrame()).toContain('运行测试')
    expect(instance.lastFrame()).toContain('Build')
    const expanded = instance.lastFrame() ?? ''
    expect(expanded.indexOf('读取文本文件')).toBeLessThan(expanded.indexOf('状态 · 完成'))
    expect(expanded.indexOf('状态 · 完成')).toBeLessThan(expanded.indexOf('Ctrl+O 收起'))
    expect(expanded).not.toContain('工具详情\n')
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

  it('paces a burst in the active terminal response', async () => {
    vi.useFakeTimers()
    try {
      const theme = createTheme('dark')
      const base = {
        runId: 'run-live', cursor: 1, progressText: '', status: 'answer', activity: '生成回答',
      }
      const target = '这是一段一次到达但应当平滑展示的较长终端回答。'.repeat(5)
      const instance = render(<Transcript items={[]} active={{...base, text: ''}} theme={theme} details={false} />)
      instance.rerender(<Transcript items={[]} active={{...base, text: target}} theme={theme} details={false} />)

      await vi.advanceTimersByTimeAsync(24)
      expect((instance.lastFrame() ?? '').length).toBeLessThan(target.length)
      await vi.advanceTimersByTimeAsync(1_000)
      expect((instance.lastFrame() ?? '').replace(/\s/gu, '')).toContain(target)
    } finally {
      vi.useRealTimers()
    }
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

    expect(instance.lastFrame()).toContain('✓ 读取文本文件 · 读取 src/app.ts')
    expect(instance.lastFrame()).not.toContain('1.2s')
    expect(instance.lastFrame()).not.toContain('参数 ·')
    instance.rerender(<Transcript items={items} theme={theme} details />)
    expect(instance.lastFrame()).toContain('src/app.ts')
    instance.rerender(<Transcript items={items} theme={theme} details={false} />)
    expect(instance.lastFrame()).not.toContain('参数 ·')
  })

  it('animates the compact live process indicator', async () => {
    const instance = render(<LiveProcessBar
      theme={createTheme('dark')}
      state={{runId: 'run-active', cursor: 0, text: '', progressText: '', status: 'running', activity: '正在生成回答'}}
    />)

    await new Promise((resolve) => setTimeout(resolve, 420))
    const frames = instance.frames.flatMap((value) => value.match(/[◐◓◑◒](?= 正在生成回答)/gu) ?? [])
    expect(new Set(frames).size).toBeGreaterThan(1)
    expect(instance.lastFrame()).not.toContain('● 正在生成回答')
    instance.unmount()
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
