import {memo, type ReactNode} from 'react'
import {Box, Text} from 'ink'
import {marked, type Token, type Tokens} from 'marked'

import {inkColor, type Theme} from './theme.js'

function inline(tokens: Token[], theme: Theme): ReactNode[] {
  return tokens.map((token, index) => {
    const key = `${token.type}-${index}`
    if (token.type === 'strong') {
      const value = token as Tokens.Strong
      return <Text key={key} bold>{inline(value.tokens, theme)}</Text>
    }
    if (token.type === 'em') {
      const value = token as Tokens.Em
      return <Text key={key} italic>{inline(value.tokens, theme)}</Text>
    }
    if (token.type === 'codespan') {
      return <Text key={key} {...inkColor(theme.accentStrong)}>{(token as Tokens.Codespan).text}</Text>
    }
    if (token.type === 'link') {
      const value = token as Tokens.Link
      return <Text key={key} underline {...inkColor(theme.secondary)}>{inline(value.tokens, theme)} ({value.href})</Text>
    }
    if (token.type === 'del') {
      const value = token as Tokens.Del
      return <Text key={key} strikethrough>{inline(value.tokens, theme)}</Text>
    }
    if (token.type === 'br') return <Text key={key}>{'\n'}</Text>
    if ('tokens' in token && token.tokens) return <Text key={key}>{inline(token.tokens, theme)}</Text>
    const text = 'text' in token && typeof token.text === 'string' ? token.text : token.raw
    return <Text key={key}>{text}</Text>
  })
}

function block(token: Token, index: number, theme: Theme): ReactNode {
  const key = `${token.type}-${index}`
  if (token.type === 'space') return null
  if (token.type === 'heading') {
    const value = token as Tokens.Heading
    return <Text key={key} bold {...inkColor(value.depth <= 2 ? theme.accentStrong : undefined)}>{inline(value.tokens, theme)}</Text>
  }
  if (token.type === 'paragraph') {
    return <Text key={key}>{inline((token as Tokens.Paragraph).tokens, theme)}</Text>
  }
  if (token.type === 'code') {
    const value = token as Tokens.Code
    return (
      <Box key={key} flexDirection="column" paddingLeft={2} marginY={1}>
        {value.lang && <Text dimColor>{value.lang}</Text>}
        <Text {...inkColor(theme.secondary)}>{value.text}</Text>
      </Box>
    )
  }
  if (token.type === 'blockquote') {
    const value = token as Tokens.Blockquote
    return <Box key={key} paddingLeft={1}><Text {...inkColor(theme.secondary)}>│ </Text><Box flexDirection="column">{value.tokens.map((item, itemIndex) => block(item, itemIndex, theme))}</Box></Box>
  }
  if (token.type === 'list') {
    const value = token as Tokens.List
    return (
      <Box key={key} flexDirection="column">
        {value.items.map((item, itemIndex) => (
          <Box key={`${key}-${itemIndex}`} paddingLeft={1}>
            <Text {...inkColor(theme.accent)}>{value.ordered ? `${Number(value.start || 1) + itemIndex}.` : '•'} </Text>
            <Text>{inline(item.tokens, theme)}</Text>
          </Box>
        ))}
      </Box>
    )
  }
  if (token.type === 'table') {
    const value = token as Tokens.Table
    const rows = [value.header, ...value.rows]
    return <Box key={key} flexDirection="column" paddingLeft={1}>{rows.map((row, rowIndex) => <Text key={`${key}-${rowIndex}`} bold={rowIndex === 0}>{row.map((cell) => cell.text).join(' │ ')}</Text>)}</Box>
  }
  if (token.type === 'hr') return <Text key={key} dimColor>────────────────────────</Text>
  return <Text key={key} dimColor>{token.raw.trim()}</Text>
}

const MarkdownText = memo(function MarkdownText({text, theme}: {text: string; theme: Theme}) {
  const tokens = marked.lexer(text, {gfm: true})
  return <Box flexDirection="column" gap={1}>{tokens.map((token, index) => block(token, index, theme))}</Box>
})

export function TerminalMarkdown({text, theme, streaming = false}: {text: string; theme: Theme; streaming?: boolean}) {
  if (!streaming) return <MarkdownText text={text} theme={theme} />

  const tokens = marked.lexer(text, {gfm: true})
  let lastContent = tokens.length - 1
  while (lastContent >= 0 && tokens[lastContent]?.type === 'space') lastContent -= 1
  const stable = tokens.slice(0, Math.max(0, lastContent)).map((token) => token.raw).join('')
  const pending = text.slice(stable.length)
  return <Box flexDirection="column" gap={1}>
    {stable && <MarkdownText text={stable} theme={theme} />}
    {pending && <MarkdownText text={pending} theme={theme} />}
  </Box>
}
