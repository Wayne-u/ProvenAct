import {useEffect, useMemo, useRef} from 'react'

import {ApiError} from '../core/api.js'
import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {RunReference} from '../domain/chat.js'
import type {FollowUp} from '../domain/followUps.js'
import type {ComposerContextItem} from './Composer.js'
import type {FollowUpActions} from './AppContracts.js'
import {useFollowUpQueue} from './useFollowUpQueue.js'

export function useAppFollowUps({
  initial, conversationId, runActive, actions, profileId, thinkingEffort, permissionMode,
  agentMode, files, references, selectedSkill, setDraft, setFiles, setReferences, setSelectedSkill, clearScope,
}: {
  initial: FollowUp[]
  conversationId: string | undefined
  runActive: boolean
  actions: FollowUpActions | undefined
  profileId: string | undefined
  thinkingEffort: ThinkingEffort
  permissionMode: PermissionMode
  agentMode: AgentMode
  files: string[]
  references: RunReference[]
  selectedSkill: string | undefined
  setDraft: (value: string) => void
  setFiles: (value: string[]) => void
  setReferences: (value: RunReference[]) => void
  setSelectedSkill: (value: string | undefined) => void
  clearScope: () => void
}) {
  const queue = useFollowUpQueue({initial, conversationId, runActive, actions})
  const restored = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (!queue.editing || restored.current === queue.editing.id) return
    restored.current = queue.editing.id
    setDraft(queue.editing.composer_text); setFiles([]); setReferences(queue.editing.references)
    setSelectedSkill(queue.editing.requested_skill ?? undefined)
  }, [queue.editing, setDraft, setFiles, setReferences, setSelectedSkill])

  const retainedContext = useMemo<ComposerContextItem[]>(() => (queue.editing?.attachments ?? []).map((item) => ({
    id: `followup-file:${item.id}`, kind: 'file', label: item.display_name,
  })), [queue.editing?.attachments])
  const fileLimit = 10 - retainedContext.length

  const submit = async (value: string, requestedSkill = selectedSkill) => {
    if (!profileId || files.length + retainedContext.length > 10) return false
    const saved = await queue.enqueueOrSave({
      content: value, composerText: value, profileId, thinkingEffort, permissionMode, agentMode,
      ...(requestedSkill ? {requestedSkill} : {}),
      references, files, retainedAttachments: queue.editing?.attachments ?? [],
    })
    if (!saved) return false
    setDraft(''); clearScope(); restored.current = undefined
    return saved
  }
  const guide = async (value: string, runId: string, generationId: string) => {
    if (!profileId || files.length + retainedContext.length > 10) return false
    const item = value.trim() || queue.editing
      ? await queue.enqueueOrSave({
          content: value, composerText: value, profileId, thinkingEffort, permissionMode, agentMode,
          ...(selectedSkill ? {requestedSkill: selectedSkill} : {}),
          references, files, retainedAttachments: queue.editing?.attachments ?? [],
        })
      : queue.items[0]
    if (!item) return false
    const guided = await queue.steer(item.id, runId, generationId)
    if (!guided) return false
    setDraft(''); clearScope(); restored.current = undefined
    return true
  }
  const beginEdit = async (id: string) => {
    const item = await queue.beginEdit(id)
    if (!item) return false
    restored.current = item.id
    setDraft(item.composer_text); setFiles([]); setReferences(item.references); setSelectedSkill(item.requested_skill ?? undefined)
    return true
  }
  const cancelEdit = async () => {
    if (!await queue.cancelEdit()) return false
    setDraft(''); clearScope(); restored.current = undefined
    return true
  }
  const remove = async (id: string) => {
    const wasEditing = queue.editing?.id === id
    if (!await queue.remove(id)) return false
    if (wasEditing) { setDraft(''); clearScope(); restored.current = undefined }
    return true
  }
  const removeContext = (item: ComposerContextItem, base: (item: ComposerContextItem) => void) => {
    if (item.id.startsWith('followup-file:')) queue.removeRetainedAttachment(item.id.slice(14))
    else base(item)
  }

  const recoverRunConflict = async (error: unknown, value: string, requestedSkill?: string) => {
    if (!(error instanceof ApiError) || error.code !== 'run_already_active' || !actions) return undefined
    try {
      const context = await actions.refresh()
      if (!context.activeRunId) return undefined
      if (context.followUps?.length) {
        setDraft(value); setFiles(files); setReferences(references); setSelectedSkill(requestedSkill)
        return {...context, notice: '当前已有一条待处理消息，输入已保留'}
      }
      queue.replace([])
      const saved = await submit(value, requestedSkill)
      if (saved) return {...context, followUps: [saved], notice: '已接入当前运行，输入已加入待处理'}
      setDraft(value); setFiles(files); setReferences(references); setSelectedSkill(requestedSkill)
      return {...context, notice: '待处理消息创建失败，输入已保留'}
    } catch (reason) { return reason as Error }
  }

  return {...queue, submit, guide, beginEdit, cancelEdit, remove, recoverRunConflict, retainedContext, fileLimit, removeContext}
}
