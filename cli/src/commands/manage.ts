import type {Command} from 'commander'
import {z} from 'zod'

import type {CliConfig} from '../core/config.js'
import {ensureReady} from '../core/ready.js'
import type {CliRuntime} from '../core/runtime.js'
import {
  conversationSchema,
  knowledgeBaseSchema,
  modelProfileSchema,
  projectSchema,
  skillSummarySchema,
} from '../core/schemas.js'

type RuntimeFactory = () => Promise<CliRuntime>

function output(value: unknown): void {
  process.stdout.write(`${JSON.stringify(value, null, 2)}\n`)
}

async function ready(factory: RuntimeFactory): Promise<CliRuntime> {
  const runtime = await factory()
  await ensureReady(runtime)
  return runtime
}

function requireYes(value: boolean | undefined): void {
  if (!value) throw new Error('永久删除或清空必须显式传入 --yes')
}

function registerProjects(program: Command, factory: RuntimeFactory): void {
  const project = program.command('project').description('项目管理')
  project.command('list').option('--archived', '显示已归档项目').action(async (options: {archived?: boolean}) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/projects?archived=${Boolean(options.archived)}`, z.array(projectSchema)))
  })
  project.command('create <root-path>').option('-n, --name <name>', '项目名称').action(async (rootPath: string, options: {name?: string}) => {
    const runtime = await ready(factory)
    output(await runtime.api.request('/projects', projectSchema, {
      method: 'POST', body: JSON.stringify({root_path: rootPath, ...(options.name ? {name: options.name} : {})}),
    }))
  })
  project.command('rename <project-id> <name>').action(async (id: string, name: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/projects/${id}`, projectSchema, {method: 'PATCH', body: JSON.stringify({name})}))
  })
  for (const action of ['archive', 'restore'] as const) {
    project.command(`${action} <project-id>`).action(async (id: string) => {
      const runtime = await ready(factory)
      output(await runtime.api.request(`/projects/${id}/${action}`, projectSchema, {method: 'POST'}))
    })
  }
  project.command('use <project-id>').description('设为 CLI 默认项目').action(async (id: string) => {
    const runtime = await ready(factory)
    const projects = await runtime.api.request('/projects', z.array(projectSchema))
    if (!projects.some((item) => item.id === id)) throw new Error(`项目不存在：${id}`)
    await runtime.configs.write({...runtime.config, projectId: id, conversationId: undefined})
    output({project_id: id})
  })
  project.command('delete <project-id>').option('--yes', '确认永久删除已归档项目').action(async (id: string, options: {yes?: boolean}) => {
    requireYes(options.yes)
    const runtime = await ready(factory)
    await runtime.api.request(`/projects/${id}`, z.undefined(), {method: 'DELETE'})
    output({deleted: id})
  })
}

function registerConversations(program: Command, factory: RuntimeFactory): void {
  const conversation = program.command('conversation').description('对话管理')
  conversation.command('list').requiredOption('-p, --project <project-id>').option('--archived', '显示已归档对话')
    .action(async (options: {project: string; archived?: boolean}) => {
      const runtime = await ready(factory)
      output(await runtime.api.request(
        `/conversations?project_id=${encodeURIComponent(options.project)}&archived=${Boolean(options.archived)}`,
        z.array(conversationSchema),
      ))
    })
  conversation.command('create [title]').requiredOption('-p, --project <project-id>').option('-m, --model <profile-id>')
    .action(async (title: string | undefined, options: {project: string; model?: string}) => {
      const runtime = await ready(factory)
      output(await runtime.api.request(`/projects/${options.project}/conversations`, conversationSchema, {
        method: 'POST',
        body: JSON.stringify({title: title ?? '新对话', ...(options.model ? {chat_profile_id: options.model} : {})}),
      }))
    })
  conversation.command('rename <conversation-id> <title>').action(async (id: string, title: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/conversations/${id}`, conversationSchema, {
      method: 'PATCH', body: JSON.stringify({title}),
    }))
  })
  conversation.command('use <conversation-id>').description('设为 CLI 默认对话').action(async (id: string) => {
    const runtime = await ready(factory)
    const conversations = await runtime.api.request('/conversations', z.array(conversationSchema))
    const selected = conversations.find((item) => item.id === id)
    if (!selected) throw new Error(`对话不存在：${id}`)
    await runtime.configs.write({
      ...runtime.config,
      projectId: selected.project_id,
      conversationId: selected.id,
    })
    output({project_id: selected.project_id, conversation_id: selected.id})
  })
  for (const action of ['archive', 'restore'] as const) {
    conversation.command(`${action} <conversation-id>`).action(async (id: string) => {
      const runtime = await ready(factory)
      output(await runtime.api.request(`/conversations/${id}/${action}`, conversationSchema, {method: 'POST'}))
    })
  }
  conversation.command('clear <conversation-id>').option('--yes', '确认清空全部消息').action(async (id: string, options: {yes?: boolean}) => {
    requireYes(options.yes)
    const runtime = await ready(factory)
    await runtime.api.request(`/conversations/${id}/messages`, z.undefined(), {method: 'DELETE'})
    output({cleared: id})
  })
  conversation.command('delete <conversation-id>').option('--yes', '确认永久删除已归档对话').action(async (id: string, options: {yes?: boolean}) => {
    requireYes(options.yes)
    const runtime = await ready(factory)
    await runtime.api.request(`/conversations/${id}`, z.undefined(), {method: 'DELETE'})
    output({deleted: id})
  })
}

function registerModels(program: Command, factory: RuntimeFactory): void {
  const model = program.command('model').description('模型配置管理')
  model.command('list').action(async () => {
    const runtime = await ready(factory)
    output(await runtime.api.request('/model-profiles', z.array(modelProfileSchema)))
  })
  model.command('use <profile-id>').description('设为 CLI 默认对话模型').action(async (id: string) => {
    const runtime = await ready(factory)
    const profiles = await runtime.api.request('/model-profiles', z.array(modelProfileSchema))
    if (!profiles.some((item) => item.id === id && item.kind === 'chat' && item.is_enabled)) {
      throw new Error(`已启用的对话模型不存在：${id}`)
    }
    await runtime.configs.write({...runtime.config, modelProfileId: id})
    output({model_profile_id: id})
  })
  model.command('default <profile-id>').description('设为服务端同类默认模型').action(async (id: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/model-profiles/${id}/default`, modelProfileSchema, {method: 'POST'}))
  })
  model.command('enable <profile-id>').action(async (id: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/model-profiles/${id}`, modelProfileSchema, {
      method: 'PATCH', body: JSON.stringify({is_enabled: true}),
    }))
  })
  model.command('disable <profile-id>').action(async (id: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/model-profiles/${id}`, modelProfileSchema, {
      method: 'PATCH', body: JSON.stringify({is_enabled: false}),
    }))
  })
  model.command('test <profile-id>').description('执行真实模型连接和工具调用测试').action(async (id: string) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/model-profiles/${id}/test`, z.record(z.string(), z.unknown()), {method: 'POST'}))
  })
}

function registerKnowledge(program: Command, factory: RuntimeFactory): void {
  const knowledge = program.command('knowledge').alias('kb').description('知识库管理')
  knowledge.command('list').action(async () => {
    const runtime = await ready(factory)
    output(await runtime.api.request('/knowledge-bases', z.array(knowledgeBaseSchema)))
  })
  knowledge.command('create <name>').option('-d, --description <text>').option('-e, --embedding <profile-id>')
    .action(async (name: string, options: {description?: string; embedding?: string}) => {
      const runtime = await ready(factory)
      output(await runtime.api.request('/knowledge-bases', knowledgeBaseSchema, {
        method: 'POST', body: JSON.stringify({
          name,
          description: options.description ?? '',
          ...(options.embedding ? {embedding_profile_id: options.embedding} : {}),
        }),
      }))
    })
  knowledge.command('delete <knowledge-base-id>').option('--yes', '确认永久删除知识库及其资料')
    .action(async (id: string, options: {yes?: boolean}) => {
      requireYes(options.yes)
      const runtime = await ready(factory)
      await runtime.api.request(`/knowledge-bases/${id}`, z.undefined(), {method: 'DELETE'})
      output({deleted: id})
    })
  for (const action of ['mount', 'unmount'] as const) {
    knowledge.command(`${action} <knowledge-base-id>`).requiredOption('-p, --project <project-id>')
      .action(async (id: string, options: {project: string}) => {
        const runtime = await ready(factory)
        const projects = await runtime.api.request('/projects', z.array(projectSchema))
        const project = projects.find((item) => item.id === options.project)
        if (!project) throw new Error(`项目不存在：${options.project}`)
        const mounted = new Set(project.knowledge_bases.map((item) => item.id))
        if (action === 'mount') mounted.add(id)
        else mounted.delete(id)
        output(await runtime.api.request(`/projects/${project.id}/knowledge-bases`, projectSchema, {
          method: 'PUT', body: JSON.stringify({knowledge_base_ids: [...mounted]}),
        }))
      })
  }
}

function registerSkills(program: Command, factory: RuntimeFactory): void {
  const skill = program.command('skill').description('项目 Skill 管理')
  skill.command('list').requiredOption('-p, --project <project-id>').action(async (options: {project: string}) => {
    const runtime = await ready(factory)
    output(await runtime.api.request(`/projects/${options.project}/skills`, z.array(skillSummarySchema)))
  })
  for (const action of ['enable', 'disable'] as const) {
    skill.command(`${action} <name>`).requiredOption('-p, --project <project-id>')
      .requiredOption('--sha256 <hash>', '当前 Skill 内容哈希')
      .action(async (name: string, options: {project: string; sha256: string}) => {
        const runtime = await ready(factory)
        output(await runtime.api.request(`/projects/${options.project}/skills/${encodeURIComponent(name)}`, skillSummarySchema, {
          method: 'PUT', body: JSON.stringify({enabled: action === 'enable', expected_sha256: options.sha256}),
        }))
      })
  }
  skill.command('delete <name>').requiredOption('-p, --project <project-id>')
    .requiredOption('--sha256 <hash>', '当前 Skill 内容哈希').option('--yes', '确认卸载 Skill')
    .action(async (name: string, options: {project: string; sha256: string; yes?: boolean}) => {
      requireYes(options.yes)
      const runtime = await ready(factory)
      await runtime.api.request(
        `/projects/${options.project}/skills/${encodeURIComponent(name)}?expected_sha256=${encodeURIComponent(options.sha256)}`,
        z.undefined(), {method: 'DELETE'},
      )
      output({deleted: name})
    })
}

function configured(config: CliConfig, key: string, value: string): CliConfig {
  if (key === 'theme' && ['auto', 'light', 'dark'].includes(value)) return {...config, theme: value as CliConfig['theme']}
  if (key === 'thinking' && ['off', 'low', 'medium', 'high', 'xhigh', 'max'].includes(value)) return {...config, thinkingEffort: value as CliConfig['thinkingEffort']}
  if (key === 'permission' && ['ask', 'auto', 'full_access'].includes(value)) return {...config, permissionMode: value as CliConfig['permissionMode']}
  if (key === 'mode' && ['default', 'plan'].includes(value)) return {...config, agentMode: value as CliConfig['agentMode']}
  if (key === 'tool-details' && ['true', 'false'].includes(value)) return {...config, toolDetails: value === 'true'}
  if (key === 'server-url') {
    const url = new URL(value)
    if (
      !['http:', 'https:'].includes(url.protocol)
      || url.pathname.replace(/\/$/, '') !== '/api'
      || url.search
      || url.hash
      || url.username
      || url.password
    ) {
      throw new Error('server-url 必须是以 /api 结尾的 HTTP(S) 地址')
    }
    return {...config, serverUrl: url.toString().replace(/\/$/, '')}
  }
  throw new Error(`不支持的配置或值：${key}=${value}`)
}

function registerConfig(program: Command, factory: RuntimeFactory): void {
  const command = program.command('config').description('CLI 本地配置')
  command.command('show').action(async () => output((await factory()).config))
  command.command('set <key> <value>').description('设置 theme、thinking、permission、mode、tool-details 或 server-url')
    .action(async (key: string, value: string) => {
      const runtime = await factory()
      const next = configured(runtime.config, key, value)
      await runtime.configs.write(next)
      output(next)
    })
}

export function registerManagementCommands(program: Command, factory: RuntimeFactory): void {
  registerProjects(program, factory)
  registerConversations(program, factory)
  registerModels(program, factory)
  registerKnowledge(program, factory)
  registerSkills(program, factory)
  registerConfig(program, factory)
}
