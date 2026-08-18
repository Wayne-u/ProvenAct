import {Text, useAnimation} from 'ink'

import type {StreamState} from '../domain/runSession.js'
import {inkColor, type Theme} from './theme.js'

const frames = ['◐', '◓', '◑', '◒'] as const

function compact(value = ''): string {
  return value.trim().replace(/\s+/gu, ' ')
}

function label(state: StreamState): string {
  if (state.status === 'canceling') return '正在取消运行…'
  if (state.status === 'awaiting_approval') return '等待批准'
  if (state.status === 'waiting_task') return compact(state.activity) || '等待后台任务'
  if (state.event?.tool && state.event.event_type !== 'tool_finished') {
    if (state.event.tool.tool_name === 'shell') {
      const command = state.event.tool.parameters.find((field) => ['命令', 'Command'].includes(field.label))?.value
      const text = Array.isArray(command) ? command.join(' ') : command
      if (text) return `! ${compact(text)}`
    }
    const summary = compact(state.event.tool.summary || state.event.detail)
    return `${state.event.tool.display_name}${summary ? ` · ${summary}` : ''}`
  }
  return compact(state.progressText) || compact(state.activity) || '正在生成回答'
}

export function LiveProcessBar({state, theme}: {state: StreamState; theme: Theme}) {
  const {frame} = useAnimation({interval: 120})
  return <Text wrap="truncate-end" {...inkColor(state.status === 'canceling' ? theme.warning : theme.accent)}>
    {frames[frame % frames.length]} {label(state)}
  </Text>
}
