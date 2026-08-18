import {describe, expect, it} from 'vitest'

import type {ToolExecution} from '../domain/chat.js'
import {terminalText, toolDetailFields, toolSummaryLines} from './toolPresentation.js'

function shell(): ToolExecution {
  return {
    id: 'tool-1', call_id: 'call-1', tool_name: 'shell', display_name: '运行 Shell 命令',
    status: 'completed', summary: 'Shell 命令退出码 0', elapsed_ms: 1200,
    parameters: [
      {label: '命令', value: 'npm test'}, {label: '工作目录', value: '.'},
      {label: '超时', value: '无限制'}, {label: '后台运行', value: '否'},
    ],
    results: [
      {label: 'Shell', value: 'PowerShell 7.5'}, {label: '命令', value: 'npm test'},
      {label: '退出码', value: '0'}, {label: '耗时', value: '1.2 秒'},
    ],
    citations: [], artifact_available: true, artifact_media_type: 'text/plain',
    artifact_byte_count: 42, error: null, error_code: '',
  }
}

describe('tool presentation', () => {
  it('keeps the shell summary useful without default or repeated fields', () => {
    const tool = shell()

    expect(toolSummaryLines(tool)).toEqual(['npm test'])
    expect(toolDetailFields(tool)).toEqual({
      parameters: [{label: '命令', value: 'npm test'}],
      results: [{label: '退出码', value: '0'}, {label: '耗时', value: '1.2 秒'}],
    })
  })

  it('removes terminal control sequences from detailed output', () => {
    expect(terminalText('\x1b[31mfailed\x1b[0m\r\nnext')).toBe('failed\nnext')
  })

  it('shows task-status watch keywords in both summary and details', () => {
    const tool: ToolExecution = {
      ...shell(), tool_name: 'task_status', display_name: '查看后台任务', summary: '后台任务仍在运行',
      parameters: [
        {label: '任务', value: 'task-1'}, {label: '动作', value: '查看'}, {label: '游标', value: '120'},
        {label: '里程碑关键词', value: ['release_ok', 'verdict']}, {label: '紧急关键词', value: ['fatal']},
        {label: '最小观察间隔', value: '5 秒'}, {label: '静默唤醒', value: '是'},
      ],
      results: [],
    }

    expect(toolSummaryLines(tool)).toEqual(['里程碑关键词 release_ok、verdict', '紧急关键词 fatal'])
    expect(toolDetailFields(tool).parameters.map((field) => field.label)).toEqual([
      '任务', '动作', '游标', '里程碑关键词', '紧急关键词', '最小观察间隔', '静默唤醒',
    ])
  })
})
