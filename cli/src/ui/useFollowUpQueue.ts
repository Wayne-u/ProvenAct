import {useCallback, useEffect, useMemo, useRef, useState} from 'react'

import {ApiError} from '../core/api.js'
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
      if (actions && reason instanceof ApiError && ['FOLLOWUP_SLOT_OCCUPIED', 'STEER_TARGET_CHANGED'].includes(reason.code)) {
        try {
          setItems(await actions.list())
        } catch (refreshError) {
          setError(`${reason.message}；状态刷新失败：${(refreshError as Error).message}`)
        }
      }
      return undefined
    } finally {
      busy.current = false; setBusyId(undefined)
    }
  }, [actions])

  const reload = useCallback(async () => {
    if (!actions) return
    try {
      setItems(await actions.list())
      setError('')
    } catch (reason) {
      setError(`刷新待处理消息失败：${(reason as Error).message}`)
    }
  }, [actions])

  const enqueueOrSave = useCallback(async (input: FollowUpInput) => {
    if (!actions) return undefined
    if (editing) {
      const saved = await run(editing.id, () => actions.update(editing.id, input))
      if (saved) setItems((current) => current.map((item) => item.id === saved.id ? saved : item))
      return saved
    }
    if (items.length) {
      setError(items[0]?.mode === 'steer' ? '当前引导尚未生效，输入已保留' : '当前已有一条待处理消息，输入已保留')
      return undefined
    }
    const created = await run('enqueue', () => actions.enqueue(input))
    if (created) setItems([created])
    return created
  }, [actions, editing, items, run])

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
    if (guided) setItems((current) => current.map((item) => item.id === id ? guided : item))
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
    enqueueOrSave, beginEdit, cancelEdit, remove, steer, removeRetainedAttachment, reload,
    replace: setItems,
    consumePromotedContext: () => setPromotedContext(undefined),
  }
}
