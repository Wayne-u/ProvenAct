import {execFile} from 'node:child_process'
import {resolve} from 'node:path'
import {promisify} from 'node:util'

import type {CliConfig} from '../core/config.js'
import type {ChatClient} from '../domain/chat.js'
import type {FollowUpClient} from '../domain/followUps.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import {projectResources} from '../domain/resources.js'
import type {AppContext} from './AppContracts.js'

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

export function selectSnapshot(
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

export async function loadAppContext(
  snapshot: NavigationSnapshot,
  chat: ChatClient,
  followUps: FollowUpClient,
  config: CliConfig,
  workingDirectory: string,
): Promise<AppContext> {
  const project = snapshot.project
  const profile = snapshot.profile
  const [messages, resources, skills, branch, budget, queued] = await Promise.all([
    snapshot.conversation ? chat.messages(snapshot.conversation.id) : Promise.resolve([]),
    projectResources(project ?? {root_path: snapshot.workingDirectory ?? workingDirectory, knowledge_bases: []}),
    project ? chat.skills(project.id) : Promise.resolve([]),
    currentGitBranch(project?.root_path ?? snapshot.workingDirectory ?? workingDirectory),
    project && profile
      ? chat.contextBudget(project.id, profile.id, snapshot.conversation?.id)
      : Promise.resolve(undefined),
    snapshot.conversation ? followUps.list(snapshot.conversation.id) : Promise.resolve([]),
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
    navigation: snapshot,
    messages: activeMessage ? messages.filter((item) => item.id !== activeMessage.id) : messages,
    events,
    ...(activeMessage?.run_id ? {activeRunId: activeMessage.run_id} : {}),
    resources,
    skills,
    ...(branch ? {gitBranch: branch} : {}),
    ...(budget ? {contextPercent: Math.round(budget.model_visible_tokens / budget.input_limit * 100)} : {}),
    ...(budget ? {contextBudget: budget} : {}),
    thinkingEffort: snapshot.conversation?.thinking_effort ?? config.thinkingEffort,
    permissionMode: snapshot.conversation?.permission_mode ?? config.permissionMode,
    agentMode: snapshot.conversation?.agent_mode ?? config.agentMode,
    followUps: queued,
  }
}
