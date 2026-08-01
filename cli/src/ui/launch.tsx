import {render} from 'ink'
import {execFile} from 'node:child_process'
import {basename, resolve} from 'node:path'
import {promisify} from 'node:util'

import {ensureAuthenticated} from '../core/auth.js'
import type {CliRuntime} from '../core/runtime.js'
import type {CliConfig} from '../core/config.js'
import {NavigationClient, type NavigationSnapshot} from '../domain/navigation.js'
import {ChatClient, type ApprovalDecision, type RunReference, type ToolApproval} from '../domain/chat.js'
import {projectResources} from '../domain/resources.js'
import {
  ManagementClient, type CollectionAction, type CollectionData, type CollectionKind,
  type ManagerAction, type ManagerData, type ManagerKind,
} from '../domain/management.js'
import {followRun, type StreamState} from '../domain/runSession.js'
import {App, type AppContext, type PromptResult, type ResumeResult} from './App.js'

const activeStatuses = new Set(['queued', 'running', 'canceling', 'awaiting_approval', 'waiting_task'])
const execFileAsync = promisify(execFile)

async function currentGitBranch(root: string): Promise<string | undefined> {
  try {
    const {stdout} = await execFileAsync('git', ['branch', '--show-current'], {cwd: root, windowsHide: true})
    return stdout.trim() || undefined
  } catch {
    return undefined
  }
}

function selectSnapshot(
  projects: NavigationSnapshot['projects'],
  conversations: NavigationSnapshot['conversations'],
  profiles: NavigationSnapshot['profiles'],
  config: CliConfig,
  conversationId?: string,
  workingDirectory?: string,
): NavigationSnapshot {
  const project = projects.find((item) => item.id === config.projectId)
  const conversation = conversationId
    ? conversations.find((item) => item.id === conversationId)
    : undefined
  const profile = profiles.find((item) => item.id === config.modelProfileId)
    ?? profiles.find((item) => item.id === conversation?.chat_profile_id)
    ?? profiles.find((item) => item.kind === 'chat' && item.is_enabled && item.is_default)
  const selectedRoot = project?.root_path ?? workingDirectory
  return {
    projects, conversations, profiles, project, conversation, profile,
    ...(selectedRoot ? {workingDirectory: selectedRoot} : {}),
  }
}

export function projectForWorkingDirectory(
  projects: NavigationSnapshot['projects'],
  workingDirectory = process.cwd(),
) {
  const current = resolve(workingDirectory)
  return projects.find((project) => resolve(project.root_path).toLocaleLowerCase() === current.toLocaleLowerCase())
}

function withSelection(config: CliConfig, values: Partial<CliConfig>): CliConfig {
  return {...config, ...values}
}

export async function launchInteractive(runtime: CliRuntime): Promise<void> {
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    throw new Error('交互模式需要 TTY；脚本调用请使用 provenact ask --json')
  }
  await runtime.backend.ensure()
  process.title = 'provenact'
  await ensureAuthenticated(runtime.api)
  const client = new NavigationClient(runtime.api)
  const workingDirectory = resolve(process.cwd())
  let [projects, profiles] = await Promise.all([client.projects(), client.profiles()])
  const project = projectForWorkingDirectory(projects, workingDirectory)
  const conversations = project ? await client.conversations(project.id) : []
  let config = withSelection(runtime.config, {projectId: project?.id, conversationId: undefined})
  let snapshot = selectSnapshot(projects, conversations, profiles, config, undefined, workingDirectory)
  const chat = new ChatClient(runtime.api)
  const management = new ManagementClient(runtime.api)

  const context = async (next: NavigationSnapshot): Promise<AppContext> => {
    const project = next.project
    const profile = next.profile
    const [messages, resources, skills, branch, budget] = await Promise.all([
      next.conversation ? chat.messages(next.conversation.id) : Promise.resolve([]),
      projectResources(project ?? {root_path: next.workingDirectory ?? workingDirectory, knowledge_bases: []}),
      project ? chat.skills(project.id) : Promise.resolve([]),
      currentGitBranch(project?.root_path ?? next.workingDirectory ?? workingDirectory),
      project && profile
        ? chat.contextBudget(project.id, profile.id, next.conversation?.id)
        : Promise.resolve(undefined),
    ])
    const events = Object.fromEntries(await Promise.all(
      messages.flatMap((message) => message.run_id ? [message.run_id] : [])
        .filter((runId, index, values) => values.indexOf(runId) === index)
        .map(async (runId) => [runId, await chat.events(runId)] as const),
    ))
    const activeMessage = messages.findLast((item) => (
      item.role === 'assistant' && item.run_id && item.run_status && activeStatuses.has(item.run_status)
    ))
    return {
      navigation: next,
      messages: activeMessage ? messages.filter((item) => item.id !== activeMessage.id) : messages,
      events,
      ...(activeMessage?.run_id ? {activeRunId: activeMessage.run_id} : {}),
      resources,
      skills,
      ...(branch ? {gitBranch: branch} : {}),
      ...(budget ? {contextPercent: Math.round(budget.model_visible_tokens / budget.input_limit * 100)} : {}),
      ...(budget ? {contextBudget: budget} : {}),
      thinkingEffort: next.conversation?.thinking_effort ?? config.thinkingEffort,
      permissionMode: next.conversation?.permission_mode ?? config.permissionMode,
      agentMode: next.conversation?.agent_mode ?? config.agentMode,
    }
  }

  const persist = async (next: NavigationSnapshot, values: Partial<CliConfig>) => {
    config = withSelection(config, values)
    await runtime.configs.write(config)
    snapshot = next
    return next
  }
  const ensureProject = async () => {
    if (snapshot.project) return snapshot.project
    const created = await client.createProject(workingDirectory, basename(workingDirectory) || workingDirectory)
    projects = [...projects, created]
    const next = selectSnapshot(
      projects, [], profiles, withSelection(config, {projectId: created.id}), undefined, workingDirectory,
    )
    await persist(next, {projectId: created.id, conversationId: undefined})
    return created
  }
  const loadManager = async (kind: ManagerKind): Promise<ManagerData> => {
    const project = await ensureProject()
    const [skills, knowledgeBases] = await Promise.all([
      kind === 'skills' && project ? chat.skills(project.id) : Promise.resolve([]),
      kind === 'knowledge' ? management.knowledgeBases() : Promise.resolve([]),
    ])
    return {
      kind, project, conversation: snapshot.conversation, skills, knowledgeBases,
      archivedProjects: [], archivedConversations: [],
    }
  }
  const onManageAction = async (action: ManagerAction, kind: ManagerKind) => {
    const project = snapshot.project
    if (action.kind === 'toggle-skill' || action.kind === 'delete-skill') {
      if (!project) throw new Error('当前没有项目')
      if (action.kind === 'toggle-skill') {
        await management.setSkill(project.id, action.name, action.enabled, action.sha256)
      } else await management.deleteSkill(project.id, action.name, action.sha256)
    } else {
      if (!project) throw new Error('当前没有项目')
      const mounted = new Set(project.knowledge_bases.map((item) => item.id))
      if (mounted.has(action.id)) mounted.delete(action.id)
      else mounted.add(action.id)
      const updated = await management.setKnowledgeBases(project.id, [...mounted])
      projects = projects.map((item) => item.id === updated.id ? updated : item)
      snapshot = {...snapshot, projects, project: updated}
    }
    const [data, nextContext] = await Promise.all([loadManager(kind), context(snapshot)])
    return {data, context: nextContext}
  }
  const loadCollection = async (kind: CollectionKind): Promise<CollectionData> => {
    if (kind === 'project') {
      const archived = await management.projects(true)
      return {
        kind,
        active: projects.map((item) => ({
          id: item.id, label: item.name, description: item.root_path, current: item.id === snapshot.project?.id,
        })),
        archived: archived.map((item) => ({
          id: item.id, label: item.name, description: item.root_path, current: false,
        })),
      }
    }
    const project = snapshot.project
    if (!project) throw new Error('当前目录尚无项目')
    const archived = await management.conversations(project.id, true)
    return {
      kind,
      active: snapshot.conversations.map((item) => ({
        id: item.id, label: item.title,
        description: item.active_run_status ? `运行中 · ${item.active_run_status}` : '未归档',
        current: item.id === snapshot.conversation?.id,
      })),
      archived: archived.map((item) => ({
        id: item.id, label: item.title, description: '已归档', current: false,
      })),
    }
  }
  const onCollectionAction = async (action: CollectionAction) => {
    if (action.entity === 'project') {
      if (action.kind === 'archive') {
        await management.archiveProject(action.id)
        projects = projects.filter((item) => item.id !== action.id)
        if (snapshot.project?.id === action.id) {
          const next = selectSnapshot(
            projects, [], profiles, withSelection(config, {projectId: undefined, conversationId: undefined}),
            undefined, workingDirectory,
          )
          await persist(next, {projectId: undefined, conversationId: undefined})
        } else snapshot = {...snapshot, projects}
      } else if (action.kind === 'restore') {
        const restored = await management.restoreProject(action.id)
        projects = [...projects.filter((item) => item.id !== restored.id), restored]
        const conversations = await client.conversations(restored.id)
        const next = selectSnapshot(
          projects, conversations, profiles, withSelection(config, {projectId: restored.id}),
          undefined, restored.root_path,
        )
        await persist(next, {projectId: restored.id, conversationId: undefined})
      } else await management.deleteProject(action.id)
    } else {
      const project = snapshot.project
      if (!project) throw new Error('当前目录尚无项目')
      if (action.kind === 'archive') {
        const wasCurrent = snapshot.conversation?.id === action.id
        await management.archiveConversation(action.id)
        const conversations = await client.conversations(project.id)
        snapshot = {...snapshot, conversations, ...(wasCurrent ? {conversation: undefined} : {})}
        if (wasCurrent) await persist(snapshot, {conversationId: undefined})
      } else if (action.kind === 'restore') {
        const restored = await management.restoreConversation(action.id)
        const conversations = await client.conversations(project.id)
        snapshot = {...snapshot, conversations, conversation: restored}
        await persist(snapshot, {conversationId: restored.id})
      } else await management.deleteConversation(action.id)
    }
    const [data, nextContext] = await Promise.all([loadCollection(action.entity), context(snapshot)])
    return {data, context: nextContext}
  }
  const onProject = async (id: string) => {
    const selected = projects.find((item) => item.id === id)
    if (!selected) throw new Error('项目不存在')
    const nextConversations = await client.conversations(id)
    const next = selectSnapshot(projects, nextConversations, profiles, withSelection(config, {
      projectId: id,
    }))
    return context(await persist(next, {projectId: id, conversationId: undefined}))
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
    const conversation = snapshot.conversation
      ? await client.updateConversation(snapshot.conversation.id, {chat_profile_id: id})
      : undefined
    const next = {...(conversation ? updateSelectedConversation(conversation) : snapshot), profile: selected}
    return context(await persist(next, {modelProfileId: id}))
  }
  const onNewConversation = async (title = '新对话') => {
    const project = await ensureProject()
    const profile = snapshot.profile
    if (!profile) throw new Error('尚无已启用的对话模型')
    const conversation = await chat.createConversation(project.id, title, profile.id, config)
    const nextConversations = await client.conversations(project.id)
    const next = selectSnapshot(projects, nextConversations, profiles, {
      ...config, projectId: project.id, conversationId: conversation.id,
    }, conversation.id)
    return context(await persist(next, {projectId: project.id, conversationId: conversation.id}))
  }
  const updateSelectedConversation = (conversation: NonNullable<NavigationSnapshot['conversation']>) => ({
    ...snapshot,
    conversation,
    conversations: snapshot.conversations.map((item) => item.id === conversation.id ? conversation : item),
  })
  const onPreference = async (kind: 'permission' | 'thinking' | 'agent', value: string) => {
    const changes = kind === 'permission'
      ? {permission_mode: value as CliConfig['permissionMode']}
      : kind === 'thinking'
        ? {
            thinking_enabled: value !== 'off',
            ...(value === 'off' ? {} : {thinking_effort: value as Exclude<CliConfig['thinkingEffort'], 'off'>}),
          }
        : {agent_mode: value as CliConfig['agentMode']}
    const values = kind === 'permission'
      ? {permissionMode: value as CliConfig['permissionMode']}
      : kind === 'thinking'
        ? {thinkingEffort: value as CliConfig['thinkingEffort']}
        : {agentMode: value as CliConfig['agentMode']}
    const previousConfig = config
    const optimisticConfig = withSelection(config, values)
    config = optimisticConfig
    try {
      const conversation = snapshot.conversation
        ? await client.updateConversation(snapshot.conversation.id, changes)
        : undefined
      const next = conversation ? updateSelectedConversation(conversation) : snapshot
      await runtime.configs.write(config)
      snapshot = next
      return {
        navigation: next,
        thinkingEffort: config.thinkingEffort,
        permissionMode: config.permissionMode,
        agentMode: config.agentMode,
      }
    } catch (error) {
      if (config === optimisticConfig) config = previousConfig
      throw error
    }
  }
  const onRename = async (title: string) => {
    if (!snapshot.conversation) throw new Error('当前没有可重命名的会话')
    const conversation = await client.updateConversation(snapshot.conversation.id, {title})
    snapshot = updateSelectedConversation(conversation)
    return {...await context(snapshot), notice: '会话已重命名'}
  }
  const onClear = async () => {
    if (!snapshot.conversation) throw new Error('当前没有可清空的会话')
    await chat.clearConversation(snapshot.conversation.id)
    return {...await context(snapshot), notice: '会话已清空'}
  }
  const onCompact = async () => {
    if (!snapshot.conversation) throw new Error('当前没有可压缩的会话')
    const result = await chat.compactConversation(snapshot.conversation.id)
    const before = Math.round(result.before_ratio * 100)
    const after = Math.round(result.after_ratio * 100)
    const notice = result.status === 'compacted'
      ? `上下文已压缩至第 ${result.generation} 代（${before}% → ${after}%）`
      : '当前没有可压缩的已完成上下文'
    return {...await context(snapshot), notice}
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
    requestedSkill?: string,
  ): Promise<PromptResult> => {
    const project = await ensureProject()
    const profile = snapshot.profile
    if (!profile) throw new Error('尚无已启用的对话模型')
    let conversation = snapshot.conversation
    if (!conversation) {
      conversation = await chat.createConversation(project.id, '新对话', profile.id, config)
      const nextConversations = await client.conversations(project.id)
      const next = selectSnapshot(projects, nextConversations, profiles, {
        ...config,
        conversationId: conversation.id,
      }, conversation.id)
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
      ...(requestedSkill ? {requestedSkill} : {}),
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
      onNewConversation={onNewConversation}
      onPreference={onPreference}
      onRename={onRename}
      onClear={onClear}
      onCompact={onCompact}
      onHome={async () => {
        const next = {...snapshot, conversation: undefined}
        return context(await persist(next, {conversationId: undefined}))
      }}
      onFork={async (runId) => {
        const result = await chat.fork(runId)
        const project = snapshot.project
        if (!project || result.conversation.project_id !== project.id) throw new Error('分叉对话不属于当前项目')
        const nextConversations = await client.conversations(project.id)
        const next = selectSnapshot(projects, nextConversations, profiles, {
          ...config, conversationId: result.conversation.id,
        }, result.conversation.id)
        const nextContext = await context(await persist(next, {conversationId: result.conversation.id}))
        return {
          ...nextContext,
          notice: result.workspace_consistent
            ? '已进入分叉对话'
            : '已进入分叉对话 · 当前工作区与所选检查点不一致',
        }
      }}
      onRollback={async (runId, mode) => {
        const result = await chat.rollback(runId, mode)
        const conversation = snapshot.conversation
        const project = snapshot.project
        if (!conversation || !project) throw new Error('当前未选择对话')
        const nextConversations = await client.conversations(project.id)
        const next = selectSnapshot(projects, nextConversations, profiles, config, conversation.id)
        const nextContext = await context(await persist(next, {conversationId: conversation.id}))
        return {
          ...nextContext,
          notice: result.context_workspace_consistent
            ? '回退完成'
            : '回退完成 · 当前会话与工作区不一致',
        }
      }}
      onOpenManager={async (kind) => {
        const data = await loadManager(kind)
        return {data, context: await context(snapshot)}
      }}
      onManageAction={onManageAction}
      onOpenCollection={async (kind) => {
        const [data, nextContext] = await Promise.all([loadCollection(kind), context(snapshot)])
        return {data, context: nextContext}
      }}
      onCollectionAction={onCollectionAction}
      onPrompt={onPrompt}
      onResume={onResume}
      onCancel={async (runId) => { await chat.cancel(runId) }}
    />,
    {maxFps: 60, exitOnCtrlC: false},
  )
  await instance.waitUntilExit()
}
