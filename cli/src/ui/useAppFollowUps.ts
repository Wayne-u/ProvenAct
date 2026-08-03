import {useEffect, useMemo, useRef} from 'react'

import type {PermissionMode, ThinkingEffort} from '../core/config.js'
import type {RunReference} from '../domain/chat.js'
import type {FollowUp} from '../domain/followUps.js'
import type {ComposerContextItem} from './Composer.js'
import type {FollowUpActions} from './AppContracts.js'
import {useFollowUpQueue} from './useFollowUpQueue.js'

export function useAppFollowUps({
  initial, conversationId, runActive, actions, profileId, thinkingEffort, permissionMode,
  files, references, setDraft, setFiles, setReferences, setSelectedSkill, clearScope,
}: {
  initial: FollowUp[]
  conversationId: string | undefined
  runActive: boolean
  actions: FollowUpActions | undefined
  profileId: string | undefined
  thinkingEffort: ThinkingEffort
  permissionMode: PermissionMode
  files: string[]
  references: RunReference[]
  setDraft: (value: string) => void
  setFiles: (value: string[]) => void
  setReferences: (value: RunReference[]) => void
  setSelectedSkill: (value: undefined) => void
  clearScope: () => void
}) {
  const queue = useFollowUpQueue({initial, conversationId, runActive, actions})
  const restored = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (!queue.editing || restored.current === queue.editing.id) return
    restored.current = queue.editing.id
    setDraft(queue.editing.composer_text); setFiles([]); setReferences(queue.editing.references); setSelectedSkill(undefined)
  }, [queue.editing, setDraft, setFiles, setReferences, setSelectedSkill])

  const retainedContext = useMemo<ComposerContextItem[]>(() => (queue.editing?.attachments ?? []).map((item) => ({
    id: `followup-file:${item.id}`, kind: 'file', label: item.display_name,
  })), [queue.editing?.attachments])
  const fileLimit = 10 - retainedContext.length

  const submit = async (value: string) => {
    if (!profileId || files.length + retainedContext.length > 10) return false
    const saved = await queue.enqueueOrSave({
      content: value, composerText: value, profileId, thinkingEffort, permissionMode,
      references, files, retainedAttachments: queue.editing?.attachments ?? [],
    })
    if (!saved) return false
    setDraft(''); clearScope(); restored.current = undefined
    return true
  }
  const beginEdit = async (id: string) => {
    const item = await queue.beginEdit(id)
    if (!item) return false
    restored.current = item.id
    setDraft(item.composer_text); setFiles([]); setReferences(item.references); setSelectedSkill(undefined)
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

  return {...queue, submit, beginEdit, cancelEdit, remove, retainedContext, fileLimit, removeContext}
}
