import {useMemo, useState} from 'react'
import {Box, Text, useInput} from 'ink'

import type {ManagerAction, ManagerData} from '../domain/management.js'
import type {AppContext} from './AppContracts.js'
import {inkColor, type Theme} from './theme.js'

interface Entry {
  id: string
  label: string
  detail: string
  enabled: boolean
  toggleable: boolean
  removable: boolean
  sha256?: string
}

const titles = {skills: 'Skill 管理', knowledge: '知识库挂载'} as const

function entries(data: ManagerData): Entry[] {
  if (data.kind === 'skills') return data.skills.map((skill) => ({
    id: skill.name,
    label: `/${skill.name}`,
    detail: skill.valid
      ? `${skill.source} · ${skill.description || skill.when_to_use || '无描述'}`
      : `${skill.source} · ${skill.errors.join('；') || '配置无效'}`,
    enabled: skill.enabled,
    toggleable: skill.valid,
    removable: skill.removable,
    sha256: skill.sha256,
  }))
  const mounted = new Set(data.project?.knowledge_bases.map((item) => item.id) ?? [])
  return data.knowledgeBases.map((knowledge) => ({
    id: knowledge.id,
    label: knowledge.name,
    detail: knowledge.description || knowledge.rag_state,
    enabled: mounted.has(knowledge.id),
    toggleable: Boolean(data.project),
    removable: false,
  }))
}

function enabledIds(items: Entry[]): Set<string> {
  return new Set(items.filter((item) => item.enabled).map((item) => item.id))
}

function sameSelection(left: Set<string>, right: Set<string>): boolean {
  return left.size === right.size && [...left].every((id) => right.has(id))
}

export function ManagementPanel({initial, theme, onAction, onContext, onClose}: {
  initial: ManagerData
  theme: Theme
  onAction: (action: ManagerAction, kind: ManagerData['kind']) => Promise<{data: ManagerData; context: AppContext}>
  onContext: (context: AppContext) => void
  onClose: () => void
}) {
  const initialItems = useMemo(() => entries(initial), [initial])
  const [data, setData] = useState(initial)
  const [selected, setSelected] = useState(0)
  const [checked, setChecked] = useState(() => enabledIds(initialItems))
  const [saved, setSaved] = useState(() => enabledIds(initialItems))
  const [confirming, setConfirming] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const items = useMemo(() => entries(data), [data])
  const index = Math.min(selected, Math.max(0, items.length - 1))
  const selectedItem = items[index]

  const apply = (action: ManagerAction) => {
    setBusy(true); setError(''); setNotice(''); setConfirming('')
    void onAction(action, data.kind).then((result) => {
      const nextItems = entries(result.data)
      const nextChecked = enabledIds(nextItems)
      setData(result.data); setChecked(nextChecked); setSaved(new Set(nextChecked)); onContext(result.context)
      setSelected((value) => Math.min(value, Math.max(0, nextItems.length - 1)))
      setNotice(action.kind === 'delete-skill' ? 'Skill 已卸载' : '更改已保存')
    }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setBusy(false))
  }

  useInput((input, key) => {
    if (busy) return
    if (key.escape) {
      if (confirming) setConfirming('')
      else onClose()
      return
    }
    if (key.upArrow) { setSelected((value) => Math.max(0, value - 1)); setConfirming(''); return }
    if (key.downArrow) { setSelected((value) => Math.min(Math.max(0, items.length - 1), value + 1)); setConfirming(''); return }
    if (input === ' ' && selectedItem?.toggleable) {
      setChecked((value) => {
        const next = new Set(value)
        if (next.has(selectedItem.id)) next.delete(selectedItem.id)
        else next.add(selectedItem.id)
        return next
      })
      setConfirming(''); setError(''); setNotice(''); return
    }
    if (key.ctrl && input === 'd' && data.kind === 'skills' && selectedItem) {
      if (!selectedItem.removable || !selectedItem.sha256) { setError('该 Skill 不可卸载'); return }
      if (confirming !== selectedItem.id) { setConfirming(selectedItem.id); setError(''); setNotice(''); return }
      apply({kind: 'delete-skill', name: selectedItem.id, sha256: selectedItem.sha256})
      return
    }
    if (!key.return) return
    if (sameSelection(checked, saved)) { setNotice('没有待保存的更改'); return }
    if (data.kind === 'knowledge') apply({kind: 'save-knowledge', ids: [...checked]})
    else apply({
      kind: 'save-skills',
      states: items.filter((item) => item.toggleable && checked.has(item.id) !== saved.has(item.id)).map((item) => ({
        name: item.id, enabled: checked.has(item.id), sha256: item.sha256!,
      })),
    })
  })

  const start = Math.max(0, Math.min(index - 4, items.length - 10))
  const emptyLabel = data.kind === 'skills' ? '当前项目没有可管理的 Skill。' : '还没有可挂载的知识库。'
  return <Box flexDirection="column" marginTop={1}>
    <Text bold {...inkColor(theme.accentStrong)}>{titles[data.kind]}</Text>
    <Text dimColor wrap="truncate-end">{data.project ? `${data.project.name} · ${data.project.root_path}` : '当前启动目录尚无项目'}</Text>
    {!data.project && <Text {...inkColor(theme.warning)}>发送第一条消息创建项目后即可保存设置。</Text>}
    <Box flexDirection="column" marginTop={1}>
      {items.slice(start, start + 10).map((item, offset) => {
        const active = start + offset === index
        return <Text key={item.id} wrap="truncate-end" dimColor={!item.toggleable} {...inkColor(active ? theme.accentStrong : undefined)}>
          {active ? '❯' : ' '} [{checked.has(item.id) ? 'x' : ' '}] <Text bold={active}>{item.label}</Text><Text dimColor>  {item.detail}</Text>
        </Text>
      })}
      {!items.length && <Text dimColor>{emptyLabel}</Text>}
    </Box>
    {confirming && <Text {...inkColor(theme.danger)}>再次按 Ctrl+D 确认卸载 Skill，Esc 取消</Text>}
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
    {notice && <Text {...inkColor(theme.success)}>✓ {notice}</Text>}
    {busy && <Text {...inkColor(theme.accent)}>● 正在保存…</Text>}
    <Text dimColor>{data.kind === 'skills'
      ? '↑↓ 选择 · Space 开关 · Enter 保存全部 · Ctrl+D 卸载 · Esc 返回'
      : '↑↓ 选择 · Space 挂载/卸载 · Enter 保存全部 · Esc 返回'}</Text>
  </Box>
}
