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
  {name: '/new', description: '在当前项目中新建对话'},
  {name: '/session', description: '浏览并切换对话'},
  {name: '/home', description: '返回当前项目主页'},
  {name: '/project', description: '切换当前项目'},
  {name: '/model', description: '切换对话模型'},
  {name: '/fork', argument: '[run-id]', aliases: ['/folk'], description: '从当前或指定运行分叉对话'},
  {name: '/revert', argument: '[run-id]', description: '回退到历史运行检查点'},
  {name: '/ref', argument: '<作用域>', argumentRequired: true, description: '引用工作区目录或知识库'},
  {name: '/clear-scope', description: '清空待发送附件与引用'},
  {name: '/details', description: '切换工具参数与结果显示'},
  {name: '/attach', argument: '<run-id>', argumentRequired: true, description: '续接已有运行'},
  {name: '/cancel', description: '取消当前运行'},
  {name: '/exit', description: '退出 CLI'},
]

export function commandsForSkills(skills: SkillSummary[]): SlashCommand[] {
  const commands = skills.filter((skill) => skill.enabled && skill.valid && skill.user_invocable).map((skill) => ({
    name: `/${skill.name}`,
    ...(skill.argument_hint ? {argument: skill.argument_hint} : {}),
    description: skill.description || skill.when_to_use || '使用此 Skill 处理下一条消息',
    skill: skill.name,
  }))
  return [...slashCommands, ...commands.sort((left, right) => left.name.localeCompare(right.name))]
}

export function filterCommands(value: string, commands = slashCommands): SlashCommand[] {
  if (!value.startsWith('/') || /\s/u.test(value)) return []
  const query = value.slice(1).toLocaleLowerCase()
  return commands.filter((item) => (
    `${item.name.slice(1)} ${item.aliases?.join(' ') ?? ''} ${item.description}`.toLocaleLowerCase().includes(query)
  ))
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
          <Text key={item.name} {...inkColor(active ? theme.accentStrong : undefined)}>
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
