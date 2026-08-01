import {useMemo, useState} from 'react'
import {Box, Text, useInput} from 'ink'

import type {ManagerAction, ManagerData} from '../domain/management.js'
import type {AppContext} from './App.js'
import {inkColor, type Theme} from './theme.js'

interface Entry {
  id: string
  label: string
  detail: string
  action: ManagerAction
  destructive?: boolean
}

const titles = {lifecycle: '项目与会话', skills: 'Skill 管理', knowledge: '知识库挂载'} as const

function entries(data: ManagerData): Entry[] {
  if (data.kind === 'skills') return data.skills.flatMap((skill) => {
    const result: Entry[] = skill.valid ? [{
      id: `skill-toggle:${skill.name}`,
      label: `${skill.enabled ? '禁用' : '启用'}  /${skill.name}`,
      detail: `${skill.source} · ${skill.description || skill.when_to_use || '无描述'}`,
      action: {kind: 'toggle-skill', name: skill.name, enabled: !skill.enabled, sha256: skill.sha256},
    }] : []
    if (skill.removable) result.push({
      id: `skill-delete:${skill.name}`, label: `卸载  /${skill.name}`,
      detail: `${skill.source} · 将删除 Skill 文件`, destructive: true,
      action: {kind: 'delete-skill', name: skill.name, sha256: skill.sha256},
    })
    return result
  })
  if (data.kind === 'knowledge') {
    const mounted = new Set(data.project?.knowledge_bases.map((item) => item.id) ?? [])
    return data.knowledgeBases.map((knowledge) => ({
      id: `knowledge:${knowledge.id}`,
      label: `${mounted.has(knowledge.id) ? '卸载' : '挂载'}  ${knowledge.name}`,
      detail: `${mounted.has(knowledge.id) ? '已挂载' : '未挂载'} · ${knowledge.description || knowledge.rag_state}`,
      action: {kind: 'toggle-knowledge', id: knowledge.id},
    }))
  }
  const result: Entry[] = []
  if (data.conversation) result.push({
    id: 'archive-conversation', label: `归档会话  ${data.conversation.title}`,
    detail: '可从本页恢复', action: {kind: 'archive-conversation'},
  })
  if (data.project) result.push({
    id: 'archive-project', label: `归档项目  ${data.project.name}`,
    detail: '项目内会话会一并归档', action: {kind: 'archive-project'},
  })
  for (const conversation of data.archivedConversations) {
    result.push({
      id: `restore-conversation:${conversation.id}`, label: `恢复会话  ${conversation.title}`,
      detail: '已归档', action: {kind: 'restore-conversation', id: conversation.id},
    }, {
      id: `delete-conversation:${conversation.id}`, label: `永久删除会话  ${conversation.title}`,
      detail: '不可恢复', destructive: true, action: {kind: 'delete-conversation', id: conversation.id},
    })
  }
  for (const project of data.archivedProjects) {
    result.push({
      id: `restore-project:${project.id}`, label: `恢复项目  ${project.name}`,
      detail: project.root_path, action: {kind: 'restore-project', id: project.id},
    }, {
      id: `delete-project:${project.id}`, label: `永久删除项目  ${project.name}`,
      detail: '删除项目记录及全部会话，不删除工作区文件', destructive: true,
      action: {kind: 'delete-project', id: project.id},
    })
  }
  return result
}

export function ManagementPanel({initial, theme, onAction, onContext, onClose}: {
  initial: ManagerData
  theme: Theme
  onAction: (action: ManagerAction, kind: ManagerData['kind']) => Promise<{data: ManagerData; context: AppContext}>
  onContext: (context: AppContext) => void
  onClose: () => void
}) {
  const [data, setData] = useState(initial)
  const [selected, setSelected] = useState(0)
  const [confirming, setConfirming] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const items = useMemo(() => entries(data), [data])
  const emptyLabel = data.kind === 'skills' ? '当前项目没有可管理的 Skill。'
    : data.kind === 'knowledge' ? '还没有可挂载的知识库。' : '这里还没有可管理的项目或会话。'
  const index = Math.min(selected, Math.max(0, items.length - 1))

  useInput((_input, key) => {
    if (busy) return
    if (key.escape) {
      if (confirming) setConfirming('')
      else onClose()
      return
    }
    if (key.upArrow) { setSelected((value) => Math.max(0, value - 1)); setConfirming(''); return }
    if (key.downArrow) { setSelected((value) => Math.min(Math.max(0, items.length - 1), value + 1)); setConfirming(''); return }
    if (!key.return || !items[index]) return
    const item = items[index]
    if (item.destructive && confirming !== item.id) { setConfirming(item.id); setError(''); return }
    setBusy(true); setConfirming(''); setError('')
    void onAction(item.action, data.kind).then((result) => {
      setData(result.data); onContext(result.context)
      setSelected((value) => Math.min(value, Math.max(0, entries(result.data).length - 1)))
    }).catch((reason: unknown) => setError((reason as Error).message)).finally(() => setBusy(false))
  })

  const start = Math.max(0, Math.min(index - 4, items.length - 9))
  return <Box flexDirection="column" marginTop={1}>
    <Text bold {...inkColor(theme.accentStrong)}>{titles[data.kind]}</Text>
    <Text dimColor>{data.project ? `${data.project.name} · ${data.project.root_path}` : '当前启动目录尚无项目'}</Text>
    <Box flexDirection="column" marginTop={1}>
      {items.slice(start, start + 9).map((item, offset) => {
        const active = start + offset === index
        return <Text key={item.id} wrap="truncate-end" {...inkColor(active ? theme.accentStrong : undefined)}>
          {active ? '❯' : ' '} <Text bold={active}>{item.label}</Text><Text dimColor>  {item.detail}</Text>
        </Text>
      })}
      {!items.length && <Text dimColor>{emptyLabel}</Text>}
    </Box>
    {confirming && <Text {...inkColor(theme.danger)}>再次按 Enter 确认永久操作，Esc 取消</Text>}
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
    {busy && <Text {...inkColor(theme.accent)}>● 正在保存…</Text>}
    <Text dimColor>↑↓ 选择 · Enter 执行 · Esc 返回</Text>
  </Box>
}
