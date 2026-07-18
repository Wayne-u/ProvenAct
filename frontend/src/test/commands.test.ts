import { describe, expect, it } from 'vitest'

import { matchingCommands, parseSlashCommand, slashCommands } from '../features/chat/commands'

describe('slash command registry', () => {
  it('filters commands while typing a slash prefix', () => {
    expect(matchingCommands('/c').map((item) => item.name)).toEqual(['/clear', '/context', '/compact'])
    expect(matchingCommands('/')).toHaveLength(slashCommands.length)
    expect(matchingCommands('普通问题')).toEqual([])
  })

  it('contains every supported command once', () => {
    const names = slashCommands.map((item) => item.name)
    expect(new Set(names).size).toBe(names.length)
    expect(names).toEqual(['/new', '/clear', '/rename', '/model', '/thinking', '/context', '/compact', '/help'])
  })

  it('parses command names case-insensitively and keeps arguments', () => {
    expect(parseSlashCommand(' /RENAME  部署记录 ')).toEqual({
      name: '/rename',
      argument: '部署记录',
    })
    expect(parseSlashCommand('普通问题')).toBeNull()
  })
})
