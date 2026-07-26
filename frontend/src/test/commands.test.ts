import { describe, expect, it } from 'vitest'

import { matchingCommands, parseSlashCommand, projectCommands, skillCommands, slashCommands } from '../features/chat/commands'

describe('slash command registry', () => {
  it('filters commands while typing a slash prefix', () => {
    expect(matchingCommands('/c').map((item) => item.name)).toEqual(['/clear', '/context', '/compact'])
    expect(matchingCommands('/')).toHaveLength(slashCommands.length)
    expect(matchingCommands('普通问题')).toEqual([])
  })

  it('parses command names case-insensitively and keeps arguments', () => {
    expect(parseSlashCommand(' /RENAME  部署记录 ')).toEqual({
      name: '/rename',
      argument: '部署记录',
    })
    expect(parseSlashCommand('普通问题')).toBeNull()
  })

  it('builds commands only for enabled, valid, user-invocable Skills', () => {
    const skills = [
      { name: 'review', description: '检查代码', argument_hint: '[范围]', enabled: true, valid: true, user_invocable: true },
      { name: 'hidden', description: '后台流程', argument_hint: '', enabled: true, valid: true, user_invocable: false },
      { name: 'disabled', description: '已停用', argument_hint: '', enabled: false, valid: true, user_invocable: true },
    ]
    const commands = skillCommands(skills)

    expect(commands).toEqual([{
      name: '/review',
      usage: '/review [范围]',
      description: '检查代码',
      skill: 'review',
    }])
    expect(matchingCommands('/r', [...slashCommands, ...commands]).map((item) => item.name)).toEqual(['/rename', '/review'])
  })

  it('lists Skill commands after built-in commands without special management order', () => {
    const commands = projectCommands([
      { name: 'review', description: '检查代码', argument_hint: '', enabled: true, valid: true, user_invocable: true },
      { name: 'skill-installer', description: '安装 Skill', argument_hint: '', enabled: true, valid: true, user_invocable: true },
      { name: 'skill-creator', description: '创建 Skill', argument_hint: '', enabled: true, valid: true, user_invocable: true },
    ])

    expect(commands.slice(-3).map((item) => item.name)).toEqual([
      '/review',
      '/skill-creator',
      '/skill-installer',
    ])
  })
})
