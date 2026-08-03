import type {RunReference} from '../domain/chat.js'
import type {CollectionKind, ManagerKind} from '../domain/management.js'
import {parseReference} from '../domain/chat.js'
import type {PickerItem} from './Picker.js'
import {preferenceItems} from './preferences.js'

export interface AppCommandActions {
  hasConversation: boolean
  busy: boolean
  detailLevel: 0 | 1 | 2
  activeRunId?: string
  historyRunIds: string[]
  exit: () => void
  draft: (value: string) => void
  notice: (value: string) => void
  help: () => void
  context: () => void
  queue: () => void
  manager: (kind: ManagerKind) => void
  collection: (kind: CollectionKind) => void
  clear: () => void
  rename: (title: string) => void
  compact: () => void
  preference: (item: PickerItem) => void
  picker: (kind: PickerItem['kind']) => void
  create: (title?: string) => void
  home: () => void
  fork: (runId: string) => void
  revert: (runId?: string) => void
  details: (level: 0 | 1 | 2) => void
  cancel?: (runId: string) => Promise<void>
  attach: (runId: string) => void
  reference: (reference: RunReference) => void
  clearScope: () => void
}

export function handleAppCommand(value: string, actions: AppCommandActions): boolean {
  if (!value.startsWith('/')) return false
  const [raw = ''] = value.split(/\s+/u, 1)
  const argument = value.slice(raw.length).trim()
  const normalized = raw.toLocaleLowerCase()
  const command = normalized === '/folk' ? '/fork' : normalized === '/kb' ? '/knowledge' : normalized
  if (command === '/exit') { actions.exit(); return true }
  if (command === '/help') { actions.draft(''); actions.help(); return true }
  if (command === '/context') { actions.draft(''); actions.context(); return true }
  if (command === '/queue') { actions.draft(''); actions.queue(); return true }
  const manager = ({'/skills': 'skills', '/knowledge': 'knowledge'} as const)[command as '/skills' | '/knowledge']
  if (manager) { actions.manager(manager); return true }
  const collection = ({'/project': 'project', '/session': 'conversation', '/conversation': 'conversation'} as const)[
    command as '/project' | '/session' | '/conversation'
  ]
  if (collection) { actions.collection(collection); return true }
  if (command === '/clear') {
    if (!actions.hasConversation) actions.notice('当前没有可清空的会话')
    else if (actions.busy) actions.notice('运行期间不能清空当前会话')
    else { actions.draft(''); actions.clear(); return true }
    actions.draft(''); return true
  }
  if (command === '/rename') {
    if (!actions.hasConversation) actions.notice('当前没有可重命名的会话')
    else if (!argument) actions.notice('用法：/rename <名称>')
    else actions.rename(argument)
    actions.draft(''); return true
  }
  if (command === '/compact') {
    if (!actions.hasConversation) actions.notice('当前没有可压缩的会话')
    else actions.compact()
    actions.draft(''); return true
  }
  const preference = ({'/permission': 'permission', '/thinking': 'thinking', '/mode': 'agent'} as const)[
    command as '/permission' | '/thinking' | '/mode'
  ]
  if (preference && argument) {
    const option = preferenceItems[preference].find((item) => item.id === argument)
    if (option) { actions.draft(''); actions.preference(option) }
    else actions.notice(`无效选项：${argument}`)
    return true
  }
  const picker = ({'/model': 'profile', '/permission': 'permission', '/thinking': 'thinking', '/mode': 'agent'} as const)[
    command as '/model' | '/permission' | '/thinking' | '/mode'
  ]
  if (picker) {
    actions.draft('')
    if (actions.busy && picker === 'agent') actions.notice('运行结束后才能切换 Build / Plan 模式')
    else actions.picker(picker)
    return true
  }
  if (command === '/new') { actions.create(argument || undefined); return true }
  if (command === '/home') { actions.home(); return true }
  if (command === '/fork') {
    const runId = argument || actions.historyRunIds[0]
    if (runId && (!argument || actions.historyRunIds.includes(runId))) actions.fork(runId)
    else actions.notice(argument ? '当前会话中找不到该运行' : '当前会话没有可分叉的终态运行')
    actions.draft(''); return true
  }
  if (command === '/revert') { actions.revert(argument || undefined); return true }
  if (command === '/details') {
    const next = actions.detailLevel === 0 ? 1 : actions.detailLevel === 1 ? 2 : 0
    actions.details(next); actions.draft(''); return true
  }
  if (command === '/cancel') {
    if (actions.activeRunId && actions.cancel) {
      actions.notice('正在取消运行…')
      void actions.cancel(actions.activeRunId).catch((error: unknown) => actions.notice((error as Error).message))
    } else actions.notice('当前没有活动运行')
    actions.draft(''); return true
  }
  if (command === '/attach') {
    if (argument) { actions.attach(argument); actions.draft('') }
    else actions.notice('用法：/attach <run-id>')
    return true
  }
  if (command === '/ref') {
    if (!argument) actions.notice('用法：/ref <目录|kb:id|folder:kb:folder>')
    else try { actions.reference(parseReference(argument)); actions.draft('') }
      catch (error) { actions.notice((error as Error).message) }
    return true
  }
  if (command === '/clear-scope') { actions.clearScope(); actions.draft(''); actions.notice(''); return true }
  actions.notice(`未知命令：${raw}（输入 / 查看可用命令）`); actions.draft('')
  return true
}
