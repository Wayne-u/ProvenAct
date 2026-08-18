import type {ToolExecution} from '../domain/chat.js'

type Field = ToolExecution['parameters'][number]

const hiddenLabels = new Set([
  'Call ID', '调用 ID', '执行 ID', 'Shell', 'Shell 版本', '策略哈希', '计划哈希',
])

function value(field: Field | undefined): string {
  if (!field) return ''
  return Array.isArray(field.value) ? field.value.join('、') : field.value
}

function findField(tool: ToolExecution, labels: string[]): Field | undefined {
  return [...tool.parameters, ...tool.results].find((field) => labels.includes(field.label))
}

function find(tool: ToolExecution, labels: string[]): string {
  return value(findField(tool, labels))
}

function labeled(tool: ToolExecution, labels: string[]): string {
  const field = findField(tool, labels)
  return field ? `${field.label} ${value(field)}` : ''
}

function meaningful(field: Field): boolean {
  const content = value(field).trim()
  if (!content || hiddenLabels.has(field.label)) return false
  if (['后台运行', 'Background'].includes(field.label) && /^(?:false|否)$/iu.test(content)) return false
  if (['超时', 'Timeout'].includes(field.label) && /^(?:0|无限|无限制|默认|none)$/iu.test(content)) return false
  if (['工作目录', '目录', 'CWD'].includes(field.label) && /^(?:\.|当前项目)$/u.test(content)) return false
  return true
}

function dedupe(fields: Field[]): Field[] {
  const seen = new Set<string>()
  return fields.filter((field) => {
    if (!meaningful(field)) return false
    const key = `${field.label}:${value(field)}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

export function toolSummaryLines(tool: ToolExecution): string[] {
  const name = tool.tool_name
  let lines: string[]
  if (name === 'task_status') {
    const keywords = [
      labeled(tool, ['里程碑关键词']),
      labeled(tool, ['紧急关键词']),
    ].filter(Boolean)
    if (keywords.length) return keywords
  }
  if (name === 'shell') {
    const command = find(tool, ['命令', 'Command'])
    const outcome = tool.status === 'running'
      ? labeled(tool, ['任务', '任务 ID', 'Task ID'])
      : labeled(tool, ['退出码', 'Exit code', '状态'])
    lines = [command, outcome].filter(Boolean).slice(0, 2)
    return lines.filter((line) => !tool.summary.includes(line))
  }
  if (name === 'read_file') {
    lines = [find(tool, ['路径', '文件', 'Path']), labeled(tool, ['行号', '起始行', '行数', '行范围', '范围', '读取行数'])].filter(Boolean)
    return lines.filter((line) => !tool.summary.includes(line))
  }
  if (name === 'edit_file') {
    lines = [find(tool, ['目标文件', '变更文件', '路径', '文件', 'Path']), labeled(tool, ['增删行', '变更', '修改', '结果'])].filter(Boolean)
    return lines.filter((line) => !tool.summary.includes(line))
  }
  if (name === 'search_code' || name === 'search' || name === 'web_search') {
    lines = [find(tool, ['搜索词', '查询', '关键词', 'Query']), labeled(tool, ['文件模式', '范围', '匹配数量', '匹配数', '结果数量', '结果数'])].filter(Boolean)
    return lines.filter((line) => !tool.summary.includes(line))
  }
  if (name === 'web_fetch') {
    lines = [find(tool, ['URL', '网址']), labeled(tool, ['状态', '结果', '页面', '内容类型'])].filter(Boolean)
    return lines.filter((line) => !tool.summary.includes(line))
  }
  return dedupe([...tool.parameters, ...tool.results]).slice(0, 2)
    .map((field) => `${field.label} · ${value(field)}`)
    .filter((line) => !tool.summary.includes(line))
}

export function toolDetailFields(tool: ToolExecution): {parameters: Field[]; results: Field[]} {
  const parameters = dedupe(tool.parameters)
  const parameterValues = new Set(parameters.map((field) => value(field)))
  const results = dedupe(tool.results).filter((field) => !parameterValues.has(value(field)))
  return {parameters, results}
}

export function terminalText(input: string): string {
  let output = ''
  for (let index = 0; index < input.length; index += 1) {
    const code = input.charCodeAt(index)
    if (code === 27) {
      const marker = input[index + 1]
      if (marker === '[') {
        index += 2
        while (index < input.length && !(input.charCodeAt(index) >= 64 && input.charCodeAt(index) <= 126)) index += 1
      } else if (marker === ']') {
        index += 2
        while (index < input.length && input.charCodeAt(index) !== 7 && !(input.charCodeAt(index) === 27 && input[index + 1] === '\\')) index += 1
        if (input.charCodeAt(index) === 27) index += 1
      }
      continue
    }
    if ((code < 32 && code !== 9 && code !== 10 && code !== 13) || code === 127) continue
    output += input[index]
  }
  return output.replace(/\r\n/gu, '\n')
}
