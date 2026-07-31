import {Box, Static, Text} from 'ink'

import type {Message, RunEvent} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {inkColor, type Theme} from './theme.js'

export type TranscriptItem =
  | {kind: 'message'; id: string; message: Message}
  | {kind: 'event'; id: string; event: RunEvent}

function MessageView({message, theme}: {message: Message; theme: Theme}) {
  const user = message.role === 'user'
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text bold {...inkColor(user ? theme.accent : theme.success)}>{user ? '你' : 'LOCAL RAG'}</Text>
      <TerminalMarkdown text={message.content || (message.status === 'running' ? '…' : '')} theme={theme} />
      {message.attachments.length > 0 && <Text dimColor>附件 · {message.attachments.map((item) => item.display_name).join('、')}</Text>}
    </Box>
  )
}

function fields(values: {label: string; value: string | string[]}[]): string {
  return values.map((item) => `${item.label}: ${Array.isArray(item.value) ? item.value.join('、') : item.value}`).join(' · ')
}

function EventView({event, theme, details}: {event: RunEvent; theme: Theme; details: boolean}) {
  if (event.event_type === 'assistant_note') {
    return <Box marginTop={1}><TerminalMarkdown text={event.detail} theme={theme} /></Box>
  }
  if (event.tool) {
    const failed = event.tool.status === 'failed'
    const running = event.tool.status === 'running'
    return (
      <Box flexDirection="column">
        <Text {...inkColor(failed ? theme.danger : running ? theme.warning : theme.secondary)}>
          {failed ? '×' : running ? '●' : '✓'} {event.tool.display_name}
          <Text dimColor> · {event.tool.summary || event.detail}{event.tool.elapsed_ms ? ` · ${event.tool.elapsed_ms}ms` : ''}</Text>
        </Text>
        {details && event.tool.parameters.length > 0 && <Text dimColor>  参数 · {fields(event.tool.parameters)}</Text>}
        {details && event.tool.results.length > 0 && <Text dimColor>  结果 · {fields(event.tool.results)}</Text>}
        {details && event.tool.error && <Text {...inkColor(theme.danger)}>  错误 · {event.tool.error}</Text>}
      </Box>
    )
  }
  return <Text {...inkColor(event.status === 'failed' ? theme.danger : theme.secondary)}>· {event.title}{event.detail ? ` · ${event.detail}` : ''}</Text>
}

function ItemView({item, theme, details}: {item: TranscriptItem; theme: Theme; details: boolean}) {
  return item.kind === 'message'
    ? <MessageView message={item.message} theme={theme} />
    : <EventView event={item.event} theme={theme} details={details} />
}

export function Transcript({items, active, theme, renderKey, details}: {
  items: TranscriptItem[]
  active?: StreamState
  theme: Theme
  renderKey: string
  details: boolean
}) {
  const activeEvent = active?.event
  const showActiveEvent = activeEvent?.tool && activeEvent.event_type !== 'tool_finished'
  return (
    <Box flexDirection="column">
      <Static key={renderKey} items={items}>
        {(item) => <ItemView key={item.id} item={item} theme={theme} details={details} />}
      </Static>
      {showActiveEvent && <EventView event={activeEvent} theme={theme} details={details} />}
      {active && (
        <Box flexDirection="column" marginTop={active.text ? 1 : 0}>
          {active.text && <Text bold {...inkColor(theme.success)}>LOCAL RAG <Text dimColor>· {active.activity || active.status}</Text></Text>}
          {active.text ? <TerminalMarkdown text={active.text} theme={theme} /> : !showActiveEvent && <Text {...inkColor(theme.accent)}>● {active.activity || '思考中…'}</Text>}
        </Box>
      )}
    </Box>
  )
}
