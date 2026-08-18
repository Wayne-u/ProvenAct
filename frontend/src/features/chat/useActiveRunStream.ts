import { type Dispatch, type MutableRefObject, type SetStateAction, useEffect } from 'react'
import { getRun, streamRun } from '../../shared/api'
import type { ConversationRun, RunEvent } from '../../shared/types'
import { mergeRunEvent } from './assistantStream'
import { isActiveRunStatus } from './conversationHistory'

export function useActiveRunStream({
  activeRunId,
  loadMessages,
  refreshConversations,
  eventCursor,
  refreshedTerminalRuns,
  refreshingTerminalRuns,
  setRuns,
  setEvents,
  setContextRefreshVersion,
  setFeedback,
  reloadFollowUps,
}: {
  activeRunId?: string
  loadMessages: (conversationId: string) => Promise<unknown>
  refreshConversations: () => Promise<void>
  eventCursor: MutableRefObject<Record<string, number>>
  refreshedTerminalRuns: MutableRefObject<Set<string>>
  refreshingTerminalRuns: MutableRefObject<Map<string, Promise<void>>>
  setRuns: Dispatch<SetStateAction<Record<string, ConversationRun>>>
  setEvents: Dispatch<SetStateAction<Record<string, RunEvent[]>>>
  setContextRefreshVersion: Dispatch<SetStateAction<number>>
  setFeedback: Dispatch<SetStateAction<string>>
  reloadFollowUps: () => Promise<unknown>
}) {
  useEffect(() => {
    if (!activeRunId) return
    const controller = new AbortController()
    let lastId = eventCursor.current[activeRunId] || 0
    let snapshotTimer: number | undefined
    const applyRunSnapshot = async (run: ConversationRun) => {
      if (controller.signal.aborted) return
      if (!isActiveRunStatus(run.status) && !refreshedTerminalRuns.current.has(run.id)) {
        let refresh = refreshingTerminalRuns.current.get(run.id)
        if (!refresh) {
          refresh = Promise.all([loadMessages(run.conversation_id), refreshConversations()])
            .then(() => {
              if (controller.signal.aborted) return
              refreshedTerminalRuns.current.add(run.id)
              setContextRefreshVersion((value) => value + 1)
            })
          refreshingTerminalRuns.current.set(run.id, refresh)
        }
        try {
          await refresh
          return
        } finally {
          if (refreshingTerminalRuns.current.get(run.id) === refresh) {
            refreshingTerminalRuns.current.delete(run.id)
          }
        }
      }
      setRuns((current) => ({ ...current, [run.id]: run }))
    }
    const updateEvent = (event: RunEvent) => {
      if (event.id <= lastId) return
      lastId = Math.max(lastId, event.id)
      eventCursor.current[activeRunId] = lastId
      setEvents((current) => mergeRunEvent(current, activeRunId, event))
      if (event.event_type === 'guidance_applied') {
        void reloadFollowUps().catch((error) => {
          if (!controller.signal.aborted) setFeedback(`刷新引导状态失败：${(error as Error).message}`)
        })
      }
      if (event.event_type.includes('context_compaction')) {
        setContextRefreshVersion((value) => value + 1)
        setRuns((current) => {
          const run = current[activeRunId]
          if (!run) return current
          return {
            ...current,
            [activeRunId]: {
              ...run,
              current_activity: event.event_type === 'context_compaction_started'
                ? '正在压缩上下文'
                : '模型正在判断是否需要工具',
            },
          }
        })
      }
      if (event.event_type === 'tool_started') {
        setRuns((current) => {
          const run = current[activeRunId]
          return run ? {
            ...current,
            [activeRunId]: { ...run, current_activity: `正在${event.title}` },
          } : current
        })
      }
      if (event.event_type === 'assistant_stream_started' || event.event_type === 'assistant_stream_delta') return
      if (event.event_type.startsWith('tool_') && event.event_type !== 'tool_finished') return
      window.clearTimeout(snapshotTimer)
      snapshotTimer = window.setTimeout(() => {
        void getRun(activeRunId).then(applyRunSnapshot).catch((error) => {
          if (!controller.signal.aborted) setFeedback(`刷新运行状态失败：${(error as Error).message}`)
        })
      }, 75)
    }
    const consume = async () => {
      while (!controller.signal.aborted) {
        try {
          lastId = await streamRun(activeRunId, lastId, updateEvent, controller.signal)
          const run = await getRun(activeRunId)
          if (controller.signal.aborted) return
          await applyRunSnapshot(run)
          if (!isActiveRunStatus(run.status)) return
        } catch (error) {
          if ((error as Error).name === 'AbortError' || controller.signal.aborted) return
          setFeedback(`事件流正在重连：${(error as Error).message}`)
          await new Promise((resolve) => window.setTimeout(resolve, 600))
        }
      }
    }
    void consume()
    return () => { controller.abort(); window.clearTimeout(snapshotTimer) }
  }, [
    activeRunId,
    eventCursor,
    loadMessages,
    refreshConversations,
    reloadFollowUps,
    refreshedTerminalRuns,
    refreshingTerminalRuns,
    setContextRefreshVersion,
    setEvents,
    setFeedback,
    setRuns,
  ])
}
