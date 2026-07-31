import {render} from 'ink'

import {ensureAuthenticated} from '../core/auth.js'
import type {CliRuntime} from '../core/runtime.js'
import type {CliConfig} from '../core/config.js'
import {NavigationClient, type NavigationSnapshot} from '../domain/navigation.js'
import {App} from './App.js'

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
  await ensureAuthenticated(runtime.api)
  const client = new NavigationClient(runtime.api)
  const [projects, profiles] = await Promise.all([client.projects(), client.profiles()])
  const project = projects.find((item) => item.id === runtime.config.projectId) ?? projects[0]
  const conversations = project ? await client.conversations(project.id) : []
  let config = runtime.config
  let snapshot = selectSnapshot(projects, conversations, profiles, config)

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
    return persist(next, {projectId: id, conversationId: next.conversation?.id})
  }
  const onConversation = async (id: string) => {
    const selected = snapshot.conversations.find((item) => item.id === id)
    if (!selected) throw new Error('对话不存在')
    const next = {...snapshot, conversation: selected}
    return persist(next, {conversationId: id})
  }
  const onProfile = async (id: string) => {
    const selected = profiles.find((item) => item.id === id)
    if (!selected) throw new Error('模型不存在')
    const next = {...snapshot, profile: selected}
    return persist(next, {modelProfileId: id})
  }

  const instance = render(
    <App
      initial={snapshot}
      themeMode={config.theme}
      onProject={onProject}
      onConversation={onConversation}
      onProfile={onProfile}
    />,
    {incrementalRendering: true, maxFps: 20},
  )
  await instance.waitUntilExit()
}
