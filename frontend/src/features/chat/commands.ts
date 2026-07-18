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
