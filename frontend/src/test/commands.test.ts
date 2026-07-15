import { describe, expect, it } from 'vitest'

import { matchingCommands, parseAgentCommand, parseSlashCommand, slashCommands } from '../features/chat/commands'

describe('slash command registry', () => {
  it('filters commands while typing a slash prefix', () => {
    expect(matchingCommands('/a').map((item) => item.name)).toEqual(['/agent'])
    expect(matchingCommands('/')).toHaveLength(slashCommands.length)
    expect(matchingCommands('普通问题')).toEqual([])
  })

  it('contains every supported command once', () => {
    const names = slashCommands.map((item) => item.name)
    expect(new Set(names).size).toBe(names.length)
    expect(names).toEqual(['/new', '/clear', '/rename', '/agent', '/model', '/thinking', '/context', '/compact', '/help'])
  })

  it('parses command names case-insensitively and keeps arguments', () => {
    expect(parseSlashCommand(' /AGENT  比较同步协议 ')).toEqual({
      name: '/agent',
      argument: '比较同步协议',
    })
    expect(parseSlashCommand('普通问题')).toBeNull()
  })

  it('parses per-run deep research overrides', () => {
    expect(parseAgentCommand('--parallel 3 --tools 16 比较同步协议')).toEqual({
      objective: '比较同步协议', parallel: 3, tools: 16,
    })
    expect(() => parseAgentCommand('--tools 8 研究')).toThrow('--tools 必须是 16～64')
  })
})
