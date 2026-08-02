import { useCallback, useEffect, useRef, useState } from 'react'
import {
  beginFollowUpEdit,
  cancelFollowUpEdit,
  deleteFollowUp,
  enqueueFollowUp,
  getFollowUps,
  steerRun,
  updateFollowUp,
} from '../../shared/api'
import type { FollowUp, FollowUpWriteInput } from '../../shared/types'

type Upload = { ordinal: number; file: File }

export function useFollowUps(
  conversationId: string | undefined,
  active: boolean,
  onError: (message: string) => void,
  onPromoted: () => void,
) {
  const [items, setItems] = useState<FollowUp[]>([])
  const [busyId, setBusyId] = useState<string | null>(null)
  const busy = useRef<string | null>(null)
  const request = useRef(0)

  const load = useCallback(async () => {
    if (!conversationId) {
      setItems([])
      return []
    }
    const current = ++request.current
    const loaded = await getFollowUps(conversationId)
    if (current === request.current) setItems(loaded)
    return loaded
  }, [conversationId])

  useEffect(() => {
    setItems([])
    void load().catch((error) => onError(`加载排队消息失败：${(error as Error).message}`))
    return () => { request.current += 1 }
  }, [load, onError])

  const editing = items.find((item) => item.status === 'editing') || null
  useEffect(() => {
    if (!conversationId || active || editing || !items.length) return
    const timer = window.setInterval(() => {
      const previousIds = new Set(items.map((item) => item.id))
      void load().then((loaded) => {
        const loadedIds = new Set(loaded.map((item) => item.id))
        if ([...previousIds].some((id) => !loadedIds.has(id))) onPromoted()
      }).catch((error) => onError(`刷新排队消息失败：${(error as Error).message}`))
    }, 600)
    return () => window.clearInterval(timer)
  }, [active, conversationId, editing, items, load, onError, onPromoted])

  const run = useCallback(async <T,>(id: string, action: () => Promise<T>) => {
    if (busy.current) return undefined
    busy.current = id
    setBusyId(id)
    try {
      return await action()
    } catch (error) {
      onError((error as Error).message)
      return undefined
    } finally {
      busy.current = null
      setBusyId(null)
    }
  }, [onError])

  const enqueue = useCallback(async (input: FollowUpWriteInput, uploads: Upload[]) => {
    if (!conversationId) return undefined
    return run('enqueue', async () => {
      const created = await enqueueFollowUp(conversationId, input, uploads)
      setItems((current) => [...current, created])
      return created
    })
  }, [conversationId, run])

  const beginEdit = useCallback(async (id: string) => {
    if (!conversationId) return undefined
    return run(id, async () => {
      const updated = await beginFollowUpEdit(conversationId, id)
      setItems((current) => current.map((item) => item.id === id ? updated : item))
      return updated
    })
  }, [conversationId, run])

  const saveEdit = useCallback(async (id: string, input: FollowUpWriteInput, uploads: Upload[]) => {
    if (!conversationId) return undefined
    return run(id, async () => {
      const updated = await updateFollowUp(conversationId, id, input, uploads)
      setItems((current) => current.map((item) => item.id === id ? updated : item))
      return updated
    })
  }, [conversationId, run])

  const cancelEdit = useCallback(async (id: string) => {
    if (!conversationId) return undefined
    return run(id, async () => {
      const updated = await cancelFollowUpEdit(conversationId, id)
      setItems((current) => current.map((item) => item.id === id ? updated : item))
      return updated
    })
  }, [conversationId, run])

  const remove = useCallback(async (id: string) => {
    if (!conversationId) return false
    return Boolean(await run(id, async () => {
      await deleteFollowUp(conversationId, id)
      setItems((current) => current.filter((item) => item.id !== id))
      return true
    }))
  }, [conversationId, run])

  const steer = useCallback(async (id: string, runId: string, generationId: string) => {
    return Boolean(await run(id, async () => {
      await steerRun(runId, id, generationId)
      setItems((current) => current.filter((item) => item.id !== id))
      return true
    }))
  }, [run])

  return { items, editing, busyId, enqueue, beginEdit, saveEdit, cancelEdit, remove, steer, reload: load }
}
