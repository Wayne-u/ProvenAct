export interface SlashCommand {
  name: string
  usage: string
  description: string
}

export interface ParsedSlashCommand {
  name: string
  argument: string
}

export const slashCommands: SlashCommand[] = [
  { name: '/new', usage: '/new [名称]', description: '新建会话' },
  { name: '/clear', usage: '/clear', description: '清空当前会话' },
  { name: '/rename', usage: '/rename <名称>', description: '重命名当前会话' },
  { name: '/agent', usage: '/agent [--parallel 1-3] [--tools 16-64] <目标>', description: '在当前对话启动深度研究' },
  { name: '/model', usage: '/model', description: '打开模型选择器' },
  { name: '/thinking', usage: '/thinking <off|low|medium|high|xhigh>', description: '设置 Thinking 强度' },
  { name: '/context', usage: '/context', description: '查看上下文预算与记忆' },
  { name: '/compact', usage: '/compact', description: '立即更新当前会话记忆' },
  { name: '/help', usage: '/help', description: '查看所有命令' },
]

export function matchingCommands(input: string): SlashCommand[] {
  if (!input.startsWith('/') || input.includes(' ')) return []
  return slashCommands.filter((command) => command.name.startsWith(input.toLowerCase()))
}

export function parseSlashCommand(input: string): ParsedSlashCommand | null {
  const value = input.trim()
  if (!value.startsWith('/')) return null
  const [name, ...rest] = value.split(/\s+/)
  return { name: name.toLowerCase(), argument: rest.join(' ').trim() }
}

export interface AgentCommand {
  objective: string
  parallel?: number
  tools?: number
}

export function parseAgentCommand(argument: string): AgentCommand {
  const tokens = argument.trim().split(/\s+/).filter(Boolean)
  const objective: string[] = []
  let parallel: number | undefined
  let tools: number | undefined
  for (let index = 0; index < tokens.length; index += 1) {
    const token = tokens[index]
    if (token !== '--parallel' && token !== '--tools') {
      objective.push(token)
      continue
    }
    const value = Number(tokens[index + 1])
    const valid = Number.isInteger(value) && (token === '--parallel' ? value >= 1 && value <= 3 : value >= 16 && value <= 64)
    if (!valid) throw new Error(token === '--parallel' ? '--parallel 必须是 1～3' : '--tools 必须是 16～64')
    if (token === '--parallel') parallel = value
    else tools = value
    index += 1
  }
  return { objective: objective.join(' '), parallel, tools }
}
