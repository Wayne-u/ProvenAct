import {useMemo, useState} from 'react'
import {Box, Text, usePaste, useWindowSize} from 'ink'

import type {CollectionAction, CollectionData, CollectionItem} from '../domain/management.js'
import type {AppContext} from './AppContracts.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

type ListedItem = CollectionItem & {archived: boolean}

function filteredItems(data: CollectionData, query: string): ListedItem[] {
  const needle = query.trim().toLocaleLowerCase()
  const include = (item: CollectionItem) => !needle
    || `${item.label} ${item.description}`.toLocaleLowerCase().includes(needle)
  return [
    ...data.active.filter(include).map((item) => ({...item, archived: false})),
    ...data.archived.filter(include).map((item) => ({...item, archived: true})),
  ]
}

export function CollectionPicker({initial, theme, onSelect, onAction, onContext, onClose}: {
  initial: CollectionData
  theme: Theme
  onSelect: (id: string) => void
  onAction: (action: CollectionAction) => Promise<{data: CollectionData; context: AppContext}>
  onContext: (context: AppContext) => void
  onClose: () => void
}) {
  const {rows} = useWindowSize()
  const [data, setData] = useState(initial)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState(0)
  const [confirming, setConfirming] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const items = useMemo(() => filteredItems(data, query), [data, query])
  const index = Math.min(selected, Math.max(0, items.length - 1))
  const selectedItem = items[index]
  const visibleCount = Math.max(4, rows - 9)
  const pageStep = Math.min(visibleCount, items.length)

  const update = (action: CollectionAction, close = false) => {
    setBusy(true); setError(''); setConfirming('')
    void onAction(action).then((result) => {
      setData(result.data); onContext(result.context)
      if (close) onClose()
      else {
        const nextItems = filteredItems(result.data, query)
        const moved = nextItems.findIndex((item) => item.id === action.id)
        setSelected((value) => moved >= 0 ? moved : Math.min(value, Math.max(0, nextItems.length - 1)))
      }
    }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setBusy(false))
  }

  usePaste((text) => setQuery((value) => value + text.replace(/[\r\n]+/g, ' ')), {isActive: !busy})
  useKeyInput((input, key) => {
    if (busy) return
    if (key.escape) {
      if (confirming) setConfirming('')
      else onClose()
      return
    }
    if (key.upArrow && items.length) { setSelected((value) => (Math.min(value, items.length - 1) - 1 + items.length) % items.length); setConfirming(''); return }
    if (key.downArrow && items.length) { setSelected((value) => (Math.min(value, items.length - 1) + 1) % items.length); setConfirming(''); return }
    if (key.pageUp && items.length) { setSelected((value) => (Math.min(value, items.length - 1) - pageStep + items.length) % items.length); setConfirming(''); return }
    if (key.pageDown && items.length) { setSelected((value) => (Math.min(value, items.length - 1) + pageStep) % items.length); setConfirming(''); return }
    if (key.home && items.length) { setSelected(0); setConfirming(''); return }
    if (key.end && items.length) { setSelected(items.length - 1); setConfirming(''); return }
    if (key.ctrl && input === 'd' && selectedItem) {
      const action = selectedItem.archived ? 'delete' : 'archive'
      const confirmation = `${action}:${selectedItem.id}`
      if (action === 'delete' && confirming !== confirmation) { setConfirming(confirmation); setError(''); return }
      update({kind: action, entity: data.kind, id: selectedItem.id})
      return
    }
    if (key.return && selectedItem) {
      if (selectedItem.archived) update({kind: 'restore', entity: data.kind, id: selectedItem.id})
      else onSelect(selectedItem.id)
      return
    }
    if (key.backspace) { setQuery((value) => value.slice(0, -1)); setSelected(0); setConfirming(''); return }
    if (!key.ctrl && !key.meta && input && !/\p{Cc}/u.test(input)) {
      setQuery((value) => value + input); setSelected(0); setConfirming('')
    }
  }, {isActive: true})

  const start = Math.max(0, Math.min(index - Math.floor(visibleCount / 2), items.length - visibleCount))
  const visible = items.slice(start, start + visibleCount)
  const activeVisible = visible.filter((item) => !item.archived)
  const archivedVisible = visible.filter((item) => item.archived)
  const renderItem = (item: ListedItem) => {
    const active = item.id === selectedItem?.id && item.archived === selectedItem?.archived
    return <Text key={`${item.archived ? 'archived' : 'active'}:${item.id}`} wrap="truncate-end" {...inkColor(active ? theme.accentStrong : undefined)}>
      {active ? '❯' : ' '} {item.current ? '● ' : '  '}<Text bold={active}>{item.label}</Text><Text dimColor>  {item.description}</Text>
    </Text>
  }
  const title = data.kind === 'project' ? '项目管理' : '会话管理'
  return <Box flexDirection="column" marginTop={1} paddingLeft={1}>
    <Text bold {...inkColor(theme.accentStrong)}>{title}</Text>
    <Text>{query || <Text dimColor>输入关键词筛选</Text>}</Text>
    <Box flexDirection="column" marginTop={1}>
      {activeVisible.length > 0 && <Text dimColor>未归档</Text>}
      {activeVisible.map(renderItem)}
      {archivedVisible.length > 0 && <Text dimColor>已归档</Text>}
      {archivedVisible.map(renderItem)}
      {!items.length && <Text dimColor>没有匹配项</Text>}
    </Box>
    {confirming && <Text {...inkColor(theme.danger)}>再次按 Ctrl+D 确认永久删除，Esc 取消</Text>}
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
    {busy && <Text {...inkColor(theme.accent)}>● 正在保存…</Text>}
    <Text dimColor>↑↓ 循环 · PgUp/PgDn 翻页 · Enter 进入/移回未归档 · Ctrl+D 归档/删除 · Esc 返回</Text>
  </Box>
}
