import {memo} from 'react'
import {Box, Text} from 'ink'

import type {AgentMode} from '../core/config.js'
import type {Message, RunEvent} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {InlineToolDetails} from './ToolDetailsPanel.js'
import {inkColor, type Theme} from './theme.js'
import {toolSummaryLines} from './toolPresentation.js'
import {usePacedText} from './usePacedText.js'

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
  const modeColor = mode === 'shell' ? theme.shell : mode === 'plan' ? theme.warning : theme.info
  return (
    <Box
      flexDirection="column" marginTop={1} borderStyle="single"
      borderLeft={false} borderRight={false} borderTop borderBottom borderColor={modeColor}
    >
      <Box><Text bold {...inkColor(modeColor)}>› </Text><TerminalMarkdown text={message.content || (message.status === 'running' ? '…' : '')} theme={theme} /></Box>
      {message.attachments.length > 0 && <Text dimColor>附件 · {message.attachments.map((item) => item.display_name).join('、')}</Text>}
      {message.references.length > 0 && <Text dimColor>引用 · {message.references.map(referenceLabel).join('、')}</Text>}
    </Box>
  )
}

function SummaryRows({values}: {values: string[]}) {
  return values.map((value, index) => <Text wrap="truncate-end" dimColor key={`${index}-${value}`}>
    {index === values.length - 1 ? '  └' : '  ├'} {value}
  </Text>)
}

function EventView({event, theme, details, fullDetails, onToolOutput}: {
  event: RunEvent; theme: Theme; details: boolean; fullDetails: boolean
  onToolOutput?: (executionId: string) => Promise<string>
}) {
  if (event.event_type.startsWith('manual_shell_')) {
    const command = event.tool?.parameters.find((item) => item.label === '命令')?.value
    const commandText = Array.isArray(command) ? command.join(' ') : command || 'PowerShell'
    const finished = event.event_type === 'manual_shell_finished'
    const failed = event.status === 'failed'
    const summary = finished ? event.tool?.summary || event.title : '运行中'
    const statusColor = failed ? theme.danger : finished ? theme.success : theme.shell
    return <Box flexDirection="column" marginTop={1}>
      <Text>
        <Text {...inkColor(statusColor)}>{failed ? '×' : finished ? '✓' : '●'} </Text>
        <Text {...inkColor(theme.shell)}>! </Text>{commandText}
        <Text dimColor> · {summary}</Text>
        {!details && event.detail && <Text dimColor> · 输出已折叠</Text>}
      </Text>
      {details && !fullDetails && event.tool && <SummaryRows values={toolSummaryLines(event.tool).filter((line) => line !== commandText)} />}
      {fullDetails && event.tool && <InlineToolDetails event={event} theme={theme} {...(onToolOutput ? {onOutput: onToolOutput} : {})} />}
    </Box>
  }
  if (event.event_type === 'assistant_note') {
    return <Box marginTop={1}><TerminalMarkdown text={event.detail} theme={theme} /></Box>
  }
  if (event.event_type === 'guidance_applied') {
    return <Box
      flexDirection="column" marginTop={1} borderStyle="single"
      borderLeft={false} borderRight={false} borderTop borderBottom borderColor={theme.warning}
    >
      <Box><Text bold {...inkColor(theme.warning)}>引导 </Text><TerminalMarkdown text={event.detail} theme={theme} /></Box>
    </Box>
  }
  if (event.tool) {
    const failed = event.status === 'failed' || ['failed', 'error'].includes(event.tool.status)
    const running = event.tool.status === 'running'
    const name = event.tool.display_name === event.tool.tool_name ? event.title : event.tool.display_name
    return (
      <Box flexDirection="column">
        <Text wrap="truncate-end" {...inkColor(failed ? theme.danger : running ? theme.warning : theme.secondary)}>
          {failed ? '×' : running ? '●' : '✓'} <Text bold>{name}</Text>
          {(event.tool.summary || event.detail) && <Text dimColor> · {event.tool.summary || event.detail}</Text>}
        </Text>
        {details && !fullDetails && <SummaryRows values={toolSummaryLines(event.tool)} />}
        {details && !fullDetails && event.tool.error && <Text wrap="truncate-end" {...inkColor(theme.danger)}>  错误 · {event.tool.error}</Text>}
        {fullDetails && <InlineToolDetails event={event} theme={theme} {...(onToolOutput ? {onOutput: onToolOutput} : {})} />}
      </Box>
    )
  }
  const color = event.status === 'failed' ? theme.danger : event.status === 'canceled' ? theme.warning : theme.secondary
  return <Text {...inkColor(color)}>· {event.title}{event.detail ? ` · ${event.detail}` : ''}</Text>
}

function ItemView({item, theme, details, fullDetails, onToolOutput}: {
  item: TranscriptItem; theme: Theme; details: boolean; fullDetails: boolean
  onToolOutput?: (executionId: string) => Promise<string>
}) {
  return item.kind === 'message'
    ? <MessageView message={item.message} {...(item.mode ? {mode: item.mode} : {})} theme={theme} />
    : <EventView event={item.event} theme={theme} details={details} fullDetails={fullDetails} {...(onToolOutput ? {onToolOutput} : {})} />
}

export interface TranscriptProps {
  items: TranscriptItem[]
  active?: StreamState
  theme: Theme
  details: boolean
  fullDetails?: boolean
  onToolOutput?: (executionId: string) => Promise<string>
}

function ActiveResponse({text, theme}: {text: string; theme: Theme}) {
  const visibleText = usePacedText(text, true)
  if (!visibleText) return null
  return <Box flexDirection="column" marginTop={1}><TerminalMarkdown text={visibleText} theme={theme} streaming /></Box>
}

export const Transcript = memo(function Transcript({items, active, theme, details, fullDetails = false, onToolOutput}: TranscriptProps) {
  return (
    <Box flexDirection="column">
      {items.map((item) => <ItemView key={item.id} item={item} theme={theme} details={details} fullDetails={fullDetails} {...(onToolOutput ? {onToolOutput} : {})} />)}
      {fullDetails && active?.event?.tool && active.event.event_type !== 'tool_finished'
        && <EventView event={active.event} theme={theme} details fullDetails {...(onToolOutput ? {onToolOutput} : {})} />}
      {active && <ActiveResponse text={active.text} theme={theme} />}
    </Box>
  )
})
