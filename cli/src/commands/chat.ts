import type {Command} from 'commander'

import {ensureAuthenticated} from '../core/auth.js'
import type {CliConfig} from '../core/config.js'
import type {CliRuntime} from '../core/runtime.js'
import {ChatClient, parseReference, type ApprovalDecision, type ConversationRun, type Message} from '../domain/chat.js'
import {NavigationClient} from '../domain/navigation.js'
import {ApprovalRequiredError, followRun, RunFailedError, type StreamState} from '../domain/runSession.js'

interface AskOptions {
  project?: string
  conversation?: string
  model?: string
  file: string[]
  ref: string[]
  json?: boolean
  quiet?: boolean
}

function collect(value: string, values: string[]): string[] {
  return [...values, value]
}

async function readStdin(): Promise<string> {
  const chunks: Buffer[] = []
  for await (const chunk of process.stdin) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk))
  return Buffer.concat(chunks).toString('utf8')
}

function select<T extends {id: string}>(items: T[], query: string | undefined, label: (item: T) => string): T | undefined {
  if (!query) return items[0]
  const selected = items.find((item) => item.id === query) ?? items.find((item) => label(item) === query)
  if (!selected) throw new Error(`找不到：${query}`)
  return selected
}

function selectContext<T extends {id: string}>(
  items: T[],
  explicit: string | undefined,
  configured: string | undefined,
  label: (item: T) => string,
): T | undefined {
  return explicit ? select(items, explicit, label) : items.find((item) => item.id === configured) ?? items[0]
}

async function prepare(runtime: CliRuntime, options: AskOptions) {
  await runtime.backend.ensure()
  await ensureAuthenticated(runtime.api)
  const navigation = new NavigationClient(runtime.api)
  const chat = new ChatClient(runtime.api)
  const projects = await navigation.projects()
  const project = selectContext(projects, options.project, runtime.config.projectId, (item) => item.name)
  if (!project) throw new Error('尚无项目，请先创建项目')
  const [conversations, profiles] = await Promise.all([
    navigation.conversations(project.id),
    navigation.profiles(),
  ])
  let conversation = selectContext(
    conversations,
    options.conversation,
    runtime.config.conversationId,
    (item) => item.title,
  )
  const chatProfiles = profiles.filter((item) => item.kind === 'chat' && item.is_enabled)
  const profile = options.model
    ? select(chatProfiles, options.model, (item) => item.name)
    : chatProfiles.find((item) => item.id === runtime.config.modelProfileId)
      ?? chatProfiles.find((item) => item.id === conversation?.chat_profile_id)
      ?? chatProfiles.find((item) => item.is_default)
      ?? chatProfiles[0]
  if (!profile) throw new Error('尚无已启用的对话模型')
  if (!conversation) conversation = await chat.createConversation(project.id, 'CLI 对话', profile.id)
  const config: CliConfig = {
    ...runtime.config,
    projectId: project.id,
    conversationId: conversation.id,
    modelProfileId: profile.id,
  }
  await runtime.configs.write(config)
  return {chat, conversation, profile, config}
}

async function connect(runtime: CliRuntime): Promise<ChatClient> {
  await runtime.backend.ensure()
  await ensureAuthenticated(runtime.api)
  return new ChatClient(runtime.api)
}

class Reporter {
  private text = ''

  constructor(private readonly json: boolean, private readonly quiet: boolean) {}

  update(state: StreamState): void {
    if (this.quiet) return
    if (this.json) {
      if (state.event) process.stdout.write(`${JSON.stringify({type: 'event', run_id: state.runId, ...state.event})}\n`)
      return
    }
    if (state.text.startsWith(this.text)) process.stdout.write(state.text.slice(this.text.length))
    else if (state.text) process.stdout.write(`\n${state.text}`)
    this.text = state.text
    if (state.event?.event_type === 'assistant_stream_finished' && state.event.status === 'continued') {
      process.stdout.write('\n')
      this.text = ''
    }
  }

  finish(run: ConversationRun, message: Message | undefined): void {
    const content = message?.content ?? this.text
    if (this.json) {
      process.stdout.write(`${JSON.stringify({type: 'result', run, message: message ?? null})}\n`)
    } else if (this.quiet) {
      process.stdout.write(content)
    } else if (content && content !== this.text) {
      process.stdout.write(`${this.text ? '\n' : ''}${content}`)
    }
    if (!this.quiet && !this.json) process.stdout.write('\n')
  }
}

async function attach(chat: ChatClient, runId: string, reporter: Reporter): Promise<void> {
  try {
    const run = await followRun(chat, runId, (state) => reporter.update(state))
    const messages = await chat.messages(run.conversation_id)
    reporter.finish(run, messages.find((item) => item.id === run.assistant_message_id))
    if (run.status === 'failed') throw new RunFailedError(run.error ?? '运行失败')
  } catch (error) {
    if (error instanceof ApprovalRequiredError) {
      console.error(`运行 ${runId} 正在等待批准；请在交互模式中处理，或稍后使用 my-rag attach ${runId}`)
      process.exitCode = 6
      return
    }
    throw error
  }
}

async function ask(runtime: CliRuntime, words: string[], options: AskOptions): Promise<void> {
  const prompt = words.join(' ').trim() || (await readStdin()).trim()
  if (!prompt && options.file.length === 0) throw new Error('请输入提示词或至少一个附件')
  const {chat, conversation, profile, config} = await prepare(runtime, options)
  const accepted = await chat.createRun(conversation.id, {
    content: prompt,
    profileId: profile.id,
    thinkingEffort: config.thinkingEffort,
    permissionMode: config.permissionMode,
    agentMode: config.agentMode,
    references: options.ref.map(parseReference),
    files: options.file,
  })
  for (const warning of accepted.warnings) console.error(`警告：${warning}`)
  await attach(chat, accepted.run.id, new Reporter(Boolean(options.json), Boolean(options.quiet)))
}

export function registerChatCommands(program: Command, runtime: () => Promise<CliRuntime>): void {
  program.command('ask [prompt...]')
    .description('发送消息并流式输出回答；省略 prompt 时从 stdin 读取')
    .option('-p, --project <id-or-name>', '项目 ID 或名称')
    .option('-c, --conversation <id-or-title>', '对话 ID 或标题')
    .option('-m, --model <id-or-name>', '模型配置 ID 或名称')
    .option('-f, --file <path>', '添加附件，可重复', collect, [])
    .option('-r, --ref <scope>', '引用路径、kb:<id> 或 folder:<kb>:<folder>，可重复', collect, [])
    .option('--json', '以 NDJSON 输出事件和结果')
    .option('-q, --quiet', '只输出最终回答')
    .action(async (words: string[], options: AskOptions) => ask(await runtime(), words, options))

  program.command('attach <run-id>')
    .description('接入已有运行并从当前事件游标继续输出')
    .option('--json', '以 NDJSON 输出事件和结果')
    .option('-q, --quiet', '只输出最终回答')
    .action(async (runId: string, options: Pick<AskOptions, 'json' | 'quiet'>) => {
      const current = await runtime()
      await attach(await connect(current), runId, new Reporter(Boolean(options.json), Boolean(options.quiet)))
    })

  const runs = program.command('run').description('控制、恢复或审批运行')
  runs.command('status <run-id>')
    .description('查看运行状态和待审批调用')
    .action(async (runId: string) => {
      const run = await (await connect(await runtime())).run(runId)
      process.stdout.write(`${JSON.stringify(run, null, 2)}\n`)
    })
  runs.command('cancel <run-id>')
    .description('取消活动运行')
    .action(async (runId: string) => {
      const run = await (await connect(await runtime())).cancel(runId)
      process.stdout.write(`${JSON.stringify({id: run.id, status: run.status})}\n`)
    })
  runs.command('retry <run-id>')
    .description('重新开始已结束的运行并接入输出')
    .option('--json', '以 NDJSON 输出事件和结果')
    .option('-q, --quiet', '只输出最终回答')
    .action(async (runId: string, options: Pick<AskOptions, 'json' | 'quiet'>) => {
      const chat = await connect(await runtime())
      const restarted = await chat.restart(runId)
      await attach(chat, restarted.id, new Reporter(Boolean(options.json), Boolean(options.quiet)))
    })
  runs.command('approve <run-id> <approval-id>')
    .description('明确处理一个待审批工具调用')
    .requiredOption('-d, --decision <decision>', 'once、conversation 或 reject')
    .action(async (runId: string, approvalId: string, options: {decision: string}) => {
      if (!['once', 'conversation', 'reject'].includes(options.decision)) {
        throw new Error('decision 必须是 once、conversation 或 reject')
      }
      const run = await (await connect(await runtime())).decideApproval(
        runId,
        approvalId,
        options.decision as ApprovalDecision,
      )
      process.stdout.write(`${JSON.stringify({id: run.id, status: run.status})}\n`)
    })
}
