import {useEffect, useMemo, useState} from 'react'
import {Box, Text, usePaste, useWindowSize} from 'ink'

import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

export interface PickerItem {
  id: string
  label: string
  description: string
  kind: 'project' | 'conversation' | 'profile' | 'permission' | 'thinking' | 'agent' | 'clear'
}

export function Picker({title, items, currentId, theme, active = true, onSelect, onCancel}: {
  title: string
  items: PickerItem[]
  currentId?: string
  theme: Theme
  active?: boolean
  onSelect: (item: PickerItem) => void
  onCancel: () => void
}) {
  const {rows} = useWindowSize()
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState(() => Math.max(0, items.findIndex((item) => item.id === currentId)))
  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase()
    return needle
      ? items.filter((item) => `${item.label} ${item.description}`.toLocaleLowerCase().includes(needle))
      : items
  }, [items, query])
  const visibleCount = Math.max(4, rows - 7)
  const pageStep = Math.min(visibleCount, filtered.length)
  const start = Math.max(0, Math.min(selected - Math.floor(visibleCount / 2), filtered.length - visibleCount))
  useEffect(() => setSelected(Math.max(0, filtered.findIndex((item) => item.id === currentId))), [currentId, query])
  usePaste((text) => setQuery((value) => value + text.replace(/[\r\n]+/g, ' ')), {isActive: active})
  useKeyInput((input, key) => {
    if (key.escape) return onCancel()
    if (key.upArrow && filtered.length) return setSelected((value) => (Math.min(value, filtered.length - 1) - 1 + filtered.length) % filtered.length)
    if (key.downArrow && filtered.length) return setSelected((value) => (Math.min(value, filtered.length - 1) + 1) % filtered.length)
    if (key.pageUp && filtered.length) return setSelected((value) => (Math.min(value, filtered.length - 1) - pageStep + filtered.length) % filtered.length)
    if (key.pageDown && filtered.length) return setSelected((value) => (Math.min(value, filtered.length - 1) + pageStep) % filtered.length)
    if (key.home && filtered.length) return setSelected(0)
    if (key.end && filtered.length) return setSelected(filtered.length - 1)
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
        {filtered.slice(start, start + visibleCount).map((item) => {
          const active = item.id === filtered[selected]?.id
          return <Text wrap="truncate-end" key={`${item.kind}-${item.id}`} {...inkColor(active ? theme.accent : undefined)}>
            {active ? '❯' : ' '} {item.id === currentId ? '● ' : '  '}<Text bold={active}>{item.label}</Text><Text dimColor>  {item.description}</Text>
          </Text>
        })}
        {!filtered.length && <Text dimColor>没有匹配项</Text>}
      </Box>
      <Text dimColor>↑↓ 循环 · PgUp/PgDn 翻页 · Enter 确认 · Esc 返回</Text>
    </Box>
  )
}
