import {memo} from 'react'
import {Box, Text} from 'ink'

import type {AgentMode} from '../core/config.js'
import type {Message, RunEvent} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {inkColor, type Theme} from './theme.js'

export type TranscriptItem =
  | {kind: 'message'; id: string; message: Message; mode?: AgentMode | 'shell'}
  | {kind: 'event'; id: string; event: RunEvent}

function referenceLabel(reference: Record<string, unknown>): string {
  if (typeof reference.display_name === 'string') return `@${reference.display_name}`
  if (reference.kind === 'workspace_path') return `@${String(reference.path ?? '项目路径')}`
  const knowledge = String(reference.knowledge_base_name ?? reference.knowledge_base_id ?? '知识库')
  if (reference.kind !== 'knowledge_folder') return `@${knowledge}`
  return `@${knowledge}/${String(reference.folder_path ?? reference.folder_id ?? '目录')}`
}

function MessageView({message, mode = 'default', theme}: {message: Message; mode?: AgentMode | 'shell'; theme: Theme}) {
  const user = message.role === 'user'
  if (!user && message.run_kind === 'manual_shell') return null
  if (!user) {
    return <Box flexDirection="column" marginTop={1}>
      <TerminalMarkdown text={message.content || (message.status === 'running' ? '…' : '')} theme={theme} />
    </Box>
  }
  return (
    <Box
      flexDirection="column" marginTop={1} paddingX={1} paddingY={1}
      backgroundColor={theme.inputBackground} borderStyle="single"
      borderLeft borderRight={false} borderTop={false} borderBottom={false}
      borderLeftColor={mode === 'shell' ? theme.shell : mode === 'plan' ? theme.warning : theme.info}
    >
      <TerminalMarkdown text={message.content || (message.status === 'running' ? '…' : '')} theme={theme} />
      {message.attachments.length > 0 && <Text dimColor>附件 · {message.attachments.map((item) => item.display_name).join('、')}</Text>}
      {message.references.length > 0 && <Text dimColor>引用 · {message.references.map(referenceLabel).join('、')}</Text>}
    </Box>
  )
}

function duration(milliseconds: number): string {
  return milliseconds >= 1_000 ? `${(milliseconds / 1_000).toFixed(1)}s` : `${milliseconds}ms`
}

function FieldRows({label, values}: {label: string; values: {label: string; value: string | string[]}[]}) {
  return values.map((item, index) => (
    <Text wrap="truncate-end" dimColor key={`${label}-${item.label}-${index}`}>
      {index === values.length - 1 ? '  └' : '  ├'} {label} · {item.label}: {Array.isArray(item.value) ? item.value.join('、') : item.value}
    </Text>
  ))
}

function EventView({event, theme, details}: {event: RunEvent; theme: Theme; details: boolean}) {
  if (event.event_type.startsWith('manual_shell_')) {
    const command = event.tool?.parameters.find((item) => item.label === '命令')?.value
    const finished = event.event_type === 'manual_shell_finished'
    const failed = event.status === 'failed'
    return <Box flexDirection="column" marginTop={1}>
      <Text {...inkColor(failed ? theme.danger : finished ? theme.success : theme.shell)}>
        {failed ? '×' : finished ? '✓' : '●'} <Text bold>! {Array.isArray(command) ? command.join(' ') : command || 'PowerShell'}</Text>
        {finished && event.tool && <Text dimColor> · {duration(event.tool.elapsed_ms)}</Text>}
      </Text>
      {event.detail && <Box marginLeft={2}><Text>{event.detail}</Text></Box>}
    </Box>
  }
  if (event.event_type === 'assistant_note') {
    return <Box marginTop={1}><TerminalMarkdown text={event.detail} theme={theme} /></Box>
  }
  if (event.tool) {
    const failed = event.status === 'failed' || ['failed', 'error'].includes(event.tool.status)
    const running = event.tool.status === 'running'
    const name = event.tool.display_name === event.tool.tool_name ? event.title : event.tool.display_name
    return (
      <Box flexDirection="column" borderStyle={details ? 'single' : undefined} borderLeft={details} borderRight={false} borderTop={false} borderBottom={false} borderLeftColor={failed ? theme.danger : theme.secondary} paddingLeft={details ? 1 : 0}>
        <Text wrap="truncate-end" {...inkColor(failed ? theme.danger : running ? theme.warning : theme.secondary)}>
          {failed ? '×' : running ? '●' : '✓'} <Text bold>{name}</Text>
          {(event.tool.summary || event.detail) && <Text dimColor> · {event.tool.summary || event.detail}</Text>}
          {event.tool.elapsed_ms > 0 && <Text dimColor> · {duration(event.tool.elapsed_ms)}</Text>}
        </Text>
        {details && <FieldRows label="参数" values={event.tool.parameters} />}
        {details && <FieldRows label="结果" values={event.tool.results} />}
        {details && event.tool.error && <Text wrap="truncate-end" {...inkColor(theme.danger)}>  错误 · {event.tool.error}</Text>}
      </Box>
    )
  }
  const color = event.status === 'failed' ? theme.danger : event.status === 'canceled' ? theme.warning : theme.secondary
  return <Text {...inkColor(color)}>· {event.title}{event.detail ? ` · ${event.detail}` : ''}</Text>
}

function ItemView({item, theme, details}: {item: TranscriptItem; theme: Theme; details: boolean}) {
  return item.kind === 'message'
    ? <MessageView message={item.message} {...(item.mode ? {mode: item.mode} : {})} theme={theme} />
    : <EventView event={item.event} theme={theme} details={details} />
}

export const Transcript = memo(function Transcript({items, active, theme, details}: {
  items: TranscriptItem[]
  active?: StreamState
  theme: Theme
  details: boolean
}) {
  const activeEvent = active?.event
  const showActiveEvent = activeEvent?.tool && activeEvent.event_type !== 'tool_finished'
  return (
    <Box flexDirection="column">
      {items.map((item) => <ItemView key={item.id} item={item} theme={theme} details={details} />)}
      {showActiveEvent && <EventView event={activeEvent} theme={theme} details={details} />}
      {active && (
        <Box flexDirection="column" marginTop={active.text ? 1 : 0}>
          {active.text ? <TerminalMarkdown text={active.text} theme={theme} /> : !showActiveEvent && <Text {...inkColor(theme.accent)}>● {active.activity || '思考中…'}</Text>}
        </Box>
      )}
    </Box>
  )
})
