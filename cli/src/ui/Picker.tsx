import {useEffect, useMemo, useState} from 'react'
import {Box, Text, useInput, usePaste} from 'ink'

import {inkColor, type Theme} from './theme.js'

export interface PickerItem {
  id: string
  label: string
  description: string
  kind: 'project' | 'conversation' | 'profile'
}

export function Picker({title, items, theme, active = true, onSelect, onCancel}: {
  title: string
  items: PickerItem[]
  theme: Theme
  active?: boolean
  onSelect: (item: PickerItem) => void
  onCancel: () => void
}) {
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState(0)
  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase()
    return needle
      ? items.filter((item) => `${item.label} ${item.description}`.toLocaleLowerCase().includes(needle))
      : items
  }, [items, query])
  useEffect(() => setSelected(0), [query])
  usePaste((text) => setQuery((value) => value + text.replace(/[\r\n]+/g, ' ')), {isActive: active})
  useInput((input, key) => {
    if (key.escape) return onCancel()
    if (key.upArrow) return setSelected((value) => Math.max(0, value - 1))
    if (key.downArrow) return setSelected((value) => Math.min(filtered.length - 1, value + 1))
    if (key.return) {
      const item = filtered[selected]
      if (item) onSelect(item)
      return
    }
    if (key.backspace) return setQuery((value) => value.slice(0, -1))
    if (!key.ctrl && !key.meta && input && !/\p{Cc}/u.test(input)) setQuery((value) => value + input)
  }, {isActive: active})
  return (
    <Box flexDirection="column" marginTop={1} paddingLeft={1}>
      <Text bold {...inkColor(theme.accentStrong)}>{title}</Text>
      <Text><Text {...inkColor(theme.accent)}>› </Text>{query || <Text dimColor>输入关键词筛选</Text>}</Text>
      <Box flexDirection="column" marginTop={1}>
        {filtered.slice(Math.max(0, selected - 5), Math.max(0, selected - 5) + 9).map((item) => {
          const active = item.id === filtered[selected]?.id
          return <Text key={`${item.kind}-${item.id}`} {...inkColor(active ? theme.accent : undefined)}>{active ? '❯' : ' '} {item.label}<Text dimColor>  {item.description}</Text></Text>
        })}
        {!filtered.length && <Text dimColor>没有匹配项</Text>}
      </Box>
      <Text dimColor>↑↓ 选择 · Enter 确认 · Esc 返回</Text>
    </Box>
  )
}
