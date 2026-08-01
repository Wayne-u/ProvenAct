import {Box, Text} from 'ink'

import type {ResourceItem} from '../domain/resources.js'
import {inkColor, type Theme} from './theme.js'

export function activeResourceQuery(value: string): {start: number; query: string} | undefined {
  const match = value.match(/(?:^|\s)@([^@\s]*)$/u)
  if (!match || match.index === undefined) return undefined
  const at = value.lastIndexOf('@')
  return {start: at, query: match[1] ?? ''}
}

export function filterResources(resources: ResourceItem[], query: string): ResourceItem[] {
  const needle = query.toLocaleLowerCase()
  return resources.filter((item) => (
    `${item.label} ${item.detail}`.toLocaleLowerCase().includes(needle)
  )).slice(0, 50)
}

export function ResourceMenu({resources, selected, theme}: {
  resources: ResourceItem[]
  selected: number
  theme: Theme
}) {
  const start = Math.max(0, Math.min(selected - 3, resources.length - 7))
  return (
    <Box flexDirection="column" paddingX={1} marginBottom={1}>
      {resources.slice(start, start + 7).map((item, index) => {
        const active = start + index === selected
        return (
          <Text wrap="truncate-end" key={item.id} {...inkColor(active ? theme.accentStrong : undefined)}>
            {active ? '❯' : ' '} <Text bold={active}>@{item.label}</Text><Text dimColor>  {item.detail}</Text>
          </Text>
        )
      })}
      <Text dimColor>  ↑↓ 选择 · Enter/Tab 添加 · Esc 收起</Text>
    </Box>
  )
}
