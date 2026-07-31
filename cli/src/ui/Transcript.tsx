import {Box, Static, Text} from 'ink'

import type {Message} from '../domain/chat.js'
import type {StreamState} from '../domain/runSession.js'
import {TerminalMarkdown} from './TerminalMarkdown.js'
import {inkColor, type Theme} from './theme.js'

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

export function Transcript({messages, active, theme, conversationId}: {
  messages: Message[]
  active?: StreamState
  theme: Theme
  conversationId?: string
}) {
  return (
    <Box flexDirection="column">
      <Static key={conversationId ?? 'new'} items={messages}>
        {(message) => <MessageView key={message.id} message={message} theme={theme} />}
      </Static>
      {active && (
        <Box flexDirection="column" marginTop={1}>
          <Text bold {...inkColor(theme.success)}>LOCAL RAG <Text dimColor>· {active.activity || active.status}</Text></Text>
          {active.text ? <TerminalMarkdown text={active.text} theme={theme} /> : <Text {...inkColor(theme.accent)}>● 思考中…</Text>}
        </Box>
      )}
    </Box>
  )
}
