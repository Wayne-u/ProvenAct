import {Box, Text} from 'ink'

import type {SkillSummary} from '../core/schemas.js'
import {inkColor, type Theme} from './theme.js'

export interface SlashCommand {
  name: string
  argument?: string
  argumentRequired?: boolean
  aliases?: string[]
  skill?: string
  description: string
}

const slashCommands: SlashCommand[] = [
  {name: '/help', description: '查看快捷键与全部命令'},
  {name: '/new', argument: '[名称]', description: '在当前项目中新建对话'},
  {name: '/clear', description: '清空当前会话'},
  {name: '/rename', argument: '<名称>', argumentRequired: true, description: '重命名当前会话'},
  {name: '/session', description: '切换、归档、恢复或删除对话'},
  {name: '/queue', description: '管理排队消息或引导当前运行'},
  {name: '/home', description: '返回当前项目主页'},
  {name: '/project', description: '切换、归档、恢复或删除项目'},
  {name: '/skills', description: '启用、禁用或卸载当前项目的 Skill'},
  {name: '/knowledge', aliases: ['/kb'], description: '挂载或卸载当前项目的知识库'},
  {name: '/model', description: '切换对话模型'},
  {name: '/thinking', description: '设置 Thinking 强度'},
  {name: '/permission', description: '设置权限模式'},
  {name: '/mode', description: '切换 Build 或 Plan 模式'},
  {name: '/context', description: '查看上下文预算'},
  {name: '/compact', description: '压缩当前会话上下文'},
  {name: '/fork', argument: '[run-id]', aliases: ['/folk'], description: '从当前或指定运行分叉对话'},
  {name: '/revert', argument: '[run-id]', description: '回退到历史运行检查点'},
  {name: '/ref', argument: '<作用域>', argumentRequired: true, description: '引用工作区目录或知识库'},
  {name: '/clear-scope', description: '清空待发送 Skill、附件与引用'},
  {name: '/details', description: '逐级展开工具详情与 Shell 输出（Ctrl+O）'},
  {name: '/attach', argument: '<run-id>', argumentRequired: true, description: '续接已有运行'},
  {name: '/cancel', description: '取消当前运行'},
  {name: '/exit', description: '退出 CLI'},
]

function singleLine(value: string): string {
  return value.replace(/\s+/gu, ' ').trim()
}

export function commandsForSkills(skills: SkillSummary[]): SlashCommand[] {
  const commands = skills.filter((skill) => skill.enabled && skill.valid && skill.user_invocable).map((skill) => ({
    name: `/${skill.name}`,
    ...(skill.argument_hint ? {argument: skill.argument_hint} : {}),
    description: singleLine(skill.description || skill.when_to_use || '使用此 Skill 处理下一条消息'),
    skill: skill.name,
  }))
  return [...slashCommands, ...commands.sort((left, right) => left.name.localeCompare(right.name))]
}

export function filterCommands(value: string, commands = slashCommands): SlashCommand[] {
  if (!value.startsWith('/') || /\s/u.test(value)) return []
  const query = value.slice(1).toLocaleLowerCase()
  return commands.filter((item) => (
    `${item.name.slice(1)} ${item.aliases?.join(' ') ?? ''} ${item.description}`.toLocaleLowerCase().includes(query)
  )).sort((left, right) => Number(right.name === value) - Number(left.name === value))
}

export function CommandMenu({commands, selected, theme}: {
  commands: SlashCommand[]
  selected: number
  theme: Theme
}) {
  const start = Math.max(0, Math.min(selected - 3, commands.length - 7))
  return (
    <Box flexDirection="column" paddingX={1} marginBottom={1}>
      {commands.slice(start, start + 7).map((item, index) => {
        const active = start + index === selected
        return (
          <Text wrap="truncate-end" key={item.name} {...inkColor(active ? theme.accentStrong : undefined)}>
            {active ? '❯' : ' '} <Text bold={active}>{item.name}</Text>
            {item.argument && <Text {...inkColor(theme.secondary)}> {item.argument}</Text>}
            <Text dimColor>  {item.description}</Text>
          </Text>
        )
      })}
      <Text dimColor>  ↑↓ 选择 · Enter 执行 · Tab 补全 · Esc 收起</Text>
    </Box>
  )
}
