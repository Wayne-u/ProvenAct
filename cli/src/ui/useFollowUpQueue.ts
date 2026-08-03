import {useCallback, useEffect, useMemo, useRef, useState} from 'react'

import type {FollowUp, FollowUpInput} from '../domain/followUps.js'
import type {AppContext, FollowUpActions} from './AppContracts.js'

export function useFollowUpQueue({initial, conversationId, runActive, actions}: {
  initial: FollowUp[]
  conversationId: string | undefined
  runActive: boolean
  actions: FollowUpActions | undefined
}) {
  const [items, setItems] = useState(initial)
  const [busyId, setBusyId] = useState<string>()
  const [error, setError] = useState('')
  const [promotedContext, setPromotedContext] = useState<AppContext>()
  const busy = useRef(false)
  const editing = useMemo(() => items.find((item) => item.status === 'editing'), [items])

  useEffect(() => { setItems(initial); setError(''); setPromotedContext(undefined) }, [conversationId])

  const run = useCallback(async <T,>(id: string, action: () => Promise<T>): Promise<T | undefined> => {
    if (busy.current) return undefined
    busy.current = true; setBusyId(id); setError('')
    try {
      return await action()
    } catch (reason) {
      setError((reason as Error).message)
      return undefined
    } finally {
      busy.current = false; setBusyId(undefined)
    }
  }, [])

  const enqueueOrSave = useCallback(async (input: FollowUpInput) => {
    if (!actions) return undefined
    if (editing) {
      const saved = await run(editing.id, () => actions.update(editing.id, input))
      if (saved) setItems((current) => current.map((item) => item.id === saved.id ? saved : item))
      return saved
    }
    const created = await run('enqueue', () => actions.enqueue(input))
    if (created) setItems((current) => [...current, created])
    return created
  }, [actions, editing, run])

  const beginEdit = useCallback(async (id: string) => {
    if (!actions) return undefined
    const updated = await run(id, () => actions.beginEdit(id))
    if (updated) setItems((current) => current.map((item) => item.id === id ? updated : item))
    return updated
  }, [actions, run])

  const cancelEdit = useCallback(async () => {
    if (!actions || !editing) return undefined
    const updated = await run(editing.id, () => actions.cancelEdit(editing.id))
    if (updated) setItems((current) => current.map((item) => item.id === updated.id ? updated : item))
    return updated
  }, [actions, editing, run])

  const remove = useCallback(async (id: string) => {
    if (!actions) return false
    const removed = await run(id, async () => { await actions.remove(id); return true })
    if (removed) setItems((current) => current.filter((item) => item.id !== id))
    return Boolean(removed)
  }, [actions, run])

  const steer = useCallback(async (id: string, runId: string, generationId: string) => {
    if (!actions) return false
    const guided = await run(id, () => actions.steer(id, runId, generationId))
    if (guided) setItems((current) => current.filter((item) => item.id !== id))
    return Boolean(guided)
  }, [actions, run])

  const removeRetainedAttachment = useCallback((id: string) => {
    setItems((current) => current.map((item) => item.status === 'editing'
      ? {...item, attachments: item.attachments.filter((attachment) => attachment.id !== id)}
      : item))
  }, [])

  useEffect(() => {
    if (!actions || !conversationId || runActive || editing || !items.length) return
    const timer = setInterval(() => {
      if (busy.current) return
      const previous = new Set(items.map((item) => item.id))
      void actions.list().then((loaded) => {
        const loadedIds = new Set(loaded.map((item) => item.id))
        setItems(loaded)
        if (![...previous].some((id) => !loadedIds.has(id))) return
        return actions.refresh().then(setPromotedContext)
      }).catch((reason: unknown) => setError(`刷新排队消息失败：${(reason as Error).message}`))
    }, 600)
    return () => clearInterval(timer)
  }, [actions, conversationId, editing, items, runActive])

  return {
    items, editing, busyId, error, promotedContext,
    enqueueOrSave, beginEdit, cancelEdit, remove, steer, removeRetainedAttachment,
    replace: setItems,
    clearError: () => setError(''),
    consumePromotedContext: () => setPromotedContext(undefined),
  }
}
