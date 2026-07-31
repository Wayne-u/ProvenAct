import {render} from 'ink'

import {ensureAuthenticated} from '../core/auth.js'
import type {CliRuntime} from '../core/runtime.js'
import type {CliConfig} from '../core/config.js'
import {NavigationClient, type NavigationSnapshot} from '../domain/navigation.js'
import {ChatClient, type ApprovalDecision, type RunReference, type ToolApproval} from '../domain/chat.js'
import {followRun, type StreamState} from '../domain/runSession.js'
import {App, type AppContext, type PromptResult, type ResumeResult} from './App.js'

const activeStatuses = new Set(['queued', 'running', 'canceling', 'awaiting_approval', 'waiting_task'])

function selectSnapshot(
  projects: NavigationSnapshot['projects'],
  conversations: NavigationSnapshot['conversations'],
  profiles: NavigationSnapshot['profiles'],
  config: CliConfig,
): NavigationSnapshot {
  const project = projects.find((item) => item.id === config.projectId) ?? projects[0]
  const conversation = conversations.find((item) => item.id === config.conversationId)
    ?? conversations[0]
  const profile = profiles.find((item) => item.id === config.modelProfileId)
    ?? profiles.find((item) => item.id === conversation?.chat_profile_id)
    ?? profiles.find((item) => item.kind === 'chat' && item.is_enabled && item.is_default)
  return {projects, conversations, profiles, project, conversation, profile}
}

function withSelection(config: CliConfig, values: Partial<CliConfig>): CliConfig {
  return {...config, ...values}
}

export async function launchInteractive(runtime: CliRuntime): Promise<void> {
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    throw new Error('交互模式需要 TTY；脚本调用请使用 my-rag ask --json')
  }
  await runtime.backend.ensure()
  process.title = 'my-rag'
  await ensureAuthenticated(runtime.api)
  const client = new NavigationClient(runtime.api)
  const [projects, profiles] = await Promise.all([client.projects(), client.profiles()])
  const project = projects.find((item) => item.id === runtime.config.projectId) ?? projects[0]
  const conversations = project ? await client.conversations(project.id) : []
  let config = runtime.config
  let snapshot = selectSnapshot(projects, conversations, profiles, config)
  const chat = new ChatClient(runtime.api)

  const context = async (next: NavigationSnapshot): Promise<AppContext> => {
    const messages = next.conversation ? await chat.messages(next.conversation.id) : []
    const activeMessage = messages.findLast((item) => (
      item.role === 'assistant' && item.run_id && item.run_status && activeStatuses.has(item.run_status)
    ))
    return {
      navigation: next,
      messages: activeMessage ? messages.filter((item) => item.id !== activeMessage.id) : messages,
      ...(activeMessage?.run_id ? {activeRunId: activeMessage.run_id} : {}),
    }
  }

  const persist = async (next: NavigationSnapshot, values: Partial<CliConfig>) => {
    config = withSelection(config, values)
    await runtime.configs.write(config)
    snapshot = next
    return next
  }
  const onProject = async (id: string) => {
    const selected = projects.find((item) => item.id === id)
    if (!selected) throw new Error('项目不存在')
    const nextConversations = await client.conversations(id)
    const next = selectSnapshot(projects, nextConversations, profiles, withSelection(config, {
      projectId: id,
      conversationId: nextConversations[0]?.id,
    }))
    return context(await persist(next, {projectId: id, conversationId: next.conversation?.id}))
  }
  const onConversation = async (id: string) => {
    const selected = snapshot.conversations.find((item) => item.id === id)
    if (!selected) throw new Error('对话不存在')
    const next = {...snapshot, conversation: selected}
    return context(await persist(next, {conversationId: id}))
  }
  const onProfile = async (id: string) => {
    const selected = profiles.find((item) => item.id === id)
    if (!selected) throw new Error('模型不存在')
    const next = {...snapshot, profile: selected}
    return {navigation: await persist(next, {modelProfileId: id}), messages: []}
  }
  const handleApprovals = (onApproval: (approval: ToolApproval) => Promise<ApprovalDecision>) => (
    async (run: Awaited<ReturnType<ChatClient['run']>>) => {
      for (const approval of run.pending_approvals) {
        await chat.decideApproval(run.id, approval.id, await onApproval(approval))
      }
    }
  )

  const onPrompt = async (
    value: string,
    files: string[],
    references: RunReference[],
    onUpdate: (state: StreamState) => void,
    onApproval: (approval: ToolApproval) => Promise<ApprovalDecision>,
  ): Promise<PromptResult> => {
    const project = snapshot.project
    const profile = snapshot.profile
    if (!project) throw new Error('尚无项目，请先创建项目')
    if (!profile) throw new Error('尚无已启用的对话模型')
    let conversation = snapshot.conversation
    if (!conversation) {
      conversation = await chat.createConversation(project.id, 'CLI 对话', profile.id)
      const nextConversations = await client.conversations(project.id)
      const next = selectSnapshot(projects, nextConversations, profiles, {
        ...config,
        conversationId: conversation.id,
      })
      await persist(next, {conversationId: conversation.id})
    }
    const accepted = await chat.createRun(conversation.id, {
      content: value,
      profileId: profile.id,
      thinkingEffort: config.thinkingEffort,
      permissionMode: config.permissionMode,
      agentMode: config.agentMode,
      references,
      files,
    })
    onUpdate({
      runId: accepted.run.id,
      cursor: 0,
      text: '',
      status: accepted.run.status,
      activity: accepted.run.current_activity,
    })
    await followRun(chat, accepted.run.id, onUpdate, {
      onApproval: handleApprovals(onApproval),
    })
    const nextMessages = await chat.messages(conversation.id)
    const userMessage = nextMessages.find((item) => item.id === accepted.user_message_id)
    const assistantMessage = nextMessages.find((item) => item.id === accepted.assistant_message_id)
    if (!userMessage || !assistantMessage) throw new Error('运行结束后未找到对应消息')
    return {context: await context(snapshot), userMessage, assistantMessage}
  }
  const onResume = async (
    runId: string,
    onUpdate: (state: StreamState) => void,
    onApproval: (approval: ToolApproval) => Promise<ApprovalDecision>,
  ): Promise<ResumeResult> => {
    const existing = await chat.run(runId)
    if (existing.conversation_id !== snapshot.conversation?.id) {
      throw new Error('只能在当前对话中续接运行，请先用 Ctrl+P 切换对话')
    }
    const run = await followRun(chat, runId, onUpdate, {
      onApproval: handleApprovals(onApproval),
    })
    const messages = await chat.messages(run.conversation_id)
    const assistantMessage = messages.find((item) => item.id === run.assistant_message_id)
    if (!assistantMessage) throw new Error('运行结束后未找到对应消息')
    return {context: await context(snapshot), assistantMessage}
  }

  const instance = render(
    <App
      initial={await context(snapshot)}
      themeMode={config.theme}
      toolDetails={config.toolDetails}
      onProject={onProject}
      onConversation={onConversation}
      onProfile={onProfile}
      onPrompt={onPrompt}
      onResume={onResume}
      onCancel={async (runId) => { await chat.cancel(runId) }}
    />,
    {incrementalRendering: true, maxFps: 20, exitOnCtrlC: false},
  )
  await instance.waitUntilExit()
}
