import {useEffect, useMemo, useState} from 'react'
import {Box, Text} from 'ink'

import {ApiError} from '../core/api.js'
import type {RunEvent} from '../domain/chat.js'
import {inkColor, type Theme} from './theme.js'
import {terminalText, toolDetailFields} from './toolPresentation.js'

const runningStates = new Set(['planned', 'running'])

function fieldValue(value: string | string[]): string {
  return Array.isArray(value) ? value.join('、') : value
}

function stateLabel(status: string): string {
  if (status === 'planned') return '等待执行'
  if (status === 'running') return '执行中'
  if (status === 'deferred') return '已转为后台任务'
  if (status === 'error') return '失败'
  if (status === 'canceled') return '已取消'
  return '完成'
}

export function InlineToolDetails({event, theme, onOutput}: {
  event: RunEvent
  theme: Theme
  onOutput?: (executionId: string) => Promise<string>
}) {
  const [output, setOutput] = useState('')
  const [error, setError] = useState('')
  const tool = event?.tool
  const shell = tool?.tool_name === 'shell'
  const running = Boolean(tool && runningStates.has(tool.status))
  const fields = useMemo(() => tool ? toolDetailFields(tool) : {parameters: [], results: []}, [tool])

  useEffect(() => {
    setOutput(''); setError('')
    if (!tool || !shell || !onOutput || tool.status === 'planned') return
    let disposed = false
    let loading = false
    const load = async () => {
      if (loading) return
      loading = true
      try {
        const value = await onOutput(tool.id)
        if (!disposed) { setOutput(terminalText(value)); setError('') }
      } catch (reason) {
        if (!disposed && !(running && reason instanceof ApiError && reason.status === 404)) setError((reason as Error).message)
      } finally { loading = false }
    }
    void load()
    if (!running) return () => { disposed = true }
    const timer = setInterval(() => { void load() }, 1000)
    return () => { disposed = true; clearInterval(timer) }
  }, [onOutput, running, shell, tool])

  const progress = event && /(?:progress|started)$/u.test(event.event_type) ? terminalText(event.detail) : ''
  const outputLines = (output || progress || error || (running ? '等待命令输出…' : '没有可显示的文本输出。')).split('\n')
  if (!tool) return null
  const command = fields.parameters.find((field) => ['命令', 'Command'].includes(field.label))
  const parameters = fields.parameters.filter((field) => field !== command)
  return <Box flexDirection="column" paddingLeft={2}>
    <Text dimColor>状态 · {stateLabel(tool.status)}</Text>
    {command && <Text wrap="wrap"><Text {...inkColor(theme.shell)}>! </Text>{fieldValue(command.value)}</Text>}
    {parameters.map((field) => <Text key={`p-${field.label}`} wrap="truncate-end" dimColor>{field.label} · {fieldValue(field.value)}</Text>)}
    {fields.results.map((field) => <Text key={`r-${field.label}`} wrap="truncate-end" dimColor>{field.label} · {fieldValue(field.value)}</Text>)}
    {tool.error && <Text wrap="wrap" {...inkColor(theme.danger)}>错误 · {tool.error}</Text>}
    {tool.error_code && <Text dimColor>错误代码 · {tool.error_code}</Text>}
    {!shell && tool.artifact_available && <Text dimColor>输出文件 · {tool.artifact_media_type ?? '未知类型'}{tool.artifact_byte_count !== null ? ` · ${tool.artifact_byte_count} bytes` : ''}</Text>}
    {tool.citations.length > 0 && <Text dimColor>引用证据 · {tool.citations.length} 条</Text>}
    {shell && <Box flexDirection="column" marginTop={1}>
      <Text bold>输出 <Text dimColor>· {tool.artifact_byte_count === null ? '实时' : `${tool.artifact_byte_count} bytes`}</Text></Text>
      {outputLines.map((line, index) => <Text key={`${index}-${line}`} wrap="wrap">{line || ' '}</Text>)}
    </Box>}
  </Box>
}
