export interface SlashCommand {
  name: string
  usage: string
  description: string
  skill?: string
}

export interface ParsedSlashCommand {
  name: string
  argument: string
}

interface CommandSkill {
  name: string
  description: string
  argument_hint: string
  enabled: boolean
  valid: boolean
  user_invocable: boolean
}

const managementSkills = new Set(['skill-creator', 'skill-installer'])

export const slashCommands: SlashCommand[] = [
  { name: '/new', usage: '/new [名称]', description: '新建会话' },
  { name: '/clear', usage: '/clear', description: '清空当前会话' },
  { name: '/rename', usage: '/rename <名称>', description: '重命名当前会话' },
  { name: '/model', usage: '/model', description: '打开模型选择器' },
  { name: '/thinking', usage: '/thinking <off|low|medium|high|xhigh>', description: '设置 Thinking 强度' },
  { name: '/context', usage: '/context', description: '查看上下文预算' },
  { name: '/compact', usage: '/compact', description: '压缩当前会话上下文' },
  { name: '/help', usage: '/help', description: '查看所有命令' },
]

export function skillCommands(skills: CommandSkill[]): SlashCommand[] {
  return skills
    .filter((skill) => skill.enabled && skill.valid && skill.user_invocable)
    .map((skill) => ({
      name: `/${skill.name}`,
      usage: `/${skill.name}${skill.argument_hint ? ` ${skill.argument_hint}` : ''}`,
      description: skill.description,
      skill: skill.name,
    }))
    .sort((left, right) => left.name.localeCompare(right.name))
}

export function projectCommands(skills: CommandSkill[]): SlashCommand[] {
  const dynamic = skillCommands(skills)
  return [
    ...dynamic.filter((command) => managementSkills.has(command.skill || '')),
    ...slashCommands,
    ...dynamic.filter((command) => !managementSkills.has(command.skill || '')),
  ]
}

export function matchingCommands(input: string, commands = slashCommands): SlashCommand[] {
  if (!input.startsWith('/') || input.includes(' ')) return []
  return commands.filter((command) => command.name.startsWith(input.toLowerCase()))
}

export function parseSlashCommand(input: string): ParsedSlashCommand | null {
  const value = input.trim()
  if (!value.startsWith('/')) return null
  const [name, ...rest] = value.split(/\s+/)
  return { name: name.toLowerCase(), argument: rest.join(' ').trim() }
}
