import {Box, Text} from 'ink'

import type {FollowUp} from '../domain/followUps.js'
import {inkColor, type Theme} from './theme.js'

function label(item: FollowUp): string {
  return item.composer_text.trim() || item.attachments.map((attachment) => attachment.display_name).join('、')
}

function stateLabel(item: FollowUp): string {
  if (item.mode === 'steer') return '引导等待生效'
  return item.status === 'editing' ? '编辑待处理' : '待处理'
}

export function FollowUpStrip({items, error, theme}: {items: FollowUp[]; error: string; theme: Theme}) {
  const item = items[0]
  if (!items.length && !error) return null
  return <Box flexDirection="column" borderStyle="single" borderColor={theme.warning} paddingX={1}>
    {items.map((item) => <Text key={item.id} wrap="truncate-end" {...inkColor(theme.warning)}>
      {item.mode === 'steer' ? '↪' : item.status === 'editing' ? '✎' : '↳'} {stateLabel(item)} · {label(item)}
    </Text>)}
    {item?.mode === 'queue' && item.status === 'pending' && <Text {...inkColor(theme.warning)}>
      [Alt+G 引导]  [Alt+E 编辑]  [Alt+D 删除]
    </Text>}
    {error && <Text {...inkColor(theme.danger)}>! {error}</Text>}
  </Box>
}
