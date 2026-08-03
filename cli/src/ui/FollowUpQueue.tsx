import {useEffect, useState} from 'react'
import {Box, Text, useWindowSize} from 'ink'

import type {FollowUp} from '../domain/followUps.js'
import {inkColor, type Theme} from './theme.js'
import {useKeyInput} from './useKeyInput.js'

function label(item: FollowUp): string {
  return item.composer_text.trim() || item.attachments.map((attachment) => attachment.display_name).join('、')
}

export function FollowUpStrip({items, error, theme}: {items: FollowUp[]; error: string; theme: Theme}) {
  if (!items.length && !error) return null
  return <Box flexDirection="column">
    {items.map((item, index) => <Text key={item.id} wrap="truncate-end">
      <Text {...inkColor(item.status === 'editing' ? theme.warning : theme.accent)}>↳ 排队 {index + 1}</Text>
      <Text dimColor> · {label(item)}{item.status === 'editing' ? ' · 编辑中' : ''}</Text>
    </Text>)}
    {error && <Text {...inkColor(theme.danger)}>! 排队操作失败：{error}</Text>}
    {items.length > 0 && <Text dimColor>/queue 管理 · 运行结束后按顺序执行</Text>}
  </Box>
}

export function FollowUpPanel({items, busyId, error, canEdit, activeRun, theme, onEdit, onSteer, onDelete, onClose}: {
  items: FollowUp[]
  busyId: string | undefined
  error: string
  canEdit: boolean
  activeRun?: {id: string; generationId: string}
  theme: Theme
  onEdit: (id: string) => Promise<boolean>
  onSteer: (id: string, runId: string, generationId: string) => Promise<boolean>
  onDelete: (id: string) => Promise<boolean>
  onClose: () => void
}) {
  const {rows} = useWindowSize()
  const [selected, setSelected] = useState(0)
  const index = Math.min(selected, Math.max(0, items.length - 1))
  const selectedItem = items[index]
  const visibleCount = Math.max(3, rows - 7)
  const start = Math.max(0, Math.min(index - Math.floor(visibleCount / 2), items.length - visibleCount))
  useEffect(() => setSelected((value) => Math.min(value, Math.max(0, items.length - 1))), [items.length])
  useKeyInput((input, key) => {
    if (busyId) return
    if (key.escape) { onClose(); return }
    if (key.upArrow && items.length) { setSelected((value) => (value - 1 + items.length) % items.length); return }
    if (key.downArrow && items.length) { setSelected((value) => (value + 1) % items.length); return }
    if (!selectedItem) return
    if (input.toLowerCase() === 'e' && canEdit && selectedItem.status === 'pending') {
      void onEdit(selectedItem.id).then((opened) => { if (opened) onClose() })
      return
    }
    if (input.toLowerCase() === 'g' && activeRun && selectedItem.status === 'pending') {
      void onSteer(selectedItem.id, activeRun.id, activeRun.generationId)
      return
    }
    if (key.ctrl && input.toLowerCase() === 'd') void onDelete(selectedItem.id)
  })
  return <Box flexDirection="column" marginTop={1} paddingLeft={1}>
    <Text bold {...inkColor(theme.accentStrong)}>排队消息</Text>
    <Text dimColor>最多 3 条 · 空闲后按顺序执行</Text>
    <Box flexDirection="column" marginTop={1}>
      {items.slice(start, start + visibleCount).map((item, offset) => {
        const active = start + offset === index
        return <Text key={item.id} bold={active} wrap="truncate-end" {...inkColor(active ? theme.accentStrong : undefined)}>
          {active ? '❯' : ' '} {start + offset + 1}. {label(item)}
          <Text dimColor> · {item.status === 'editing' ? '编辑中' : '等待中'} · {item.thinking_effort} · {item.permission_mode}</Text>
        </Text>
      })}
      {!items.length && <Text dimColor>当前没有排队消息。</Text>}
    </Box>
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
    {busyId && <Text {...inkColor(theme.accent)}>◐ 正在处理…</Text>}
    <Text dimColor>↑↓ 循环 · E 撤回编辑 · G 引导当前运行 · Ctrl+D 删除 · Esc 返回</Text>
  </Box>
}
