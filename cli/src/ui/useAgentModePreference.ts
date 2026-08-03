import {useRef} from 'react'

import type {AgentMode} from '../core/config.js'
import type {PreferenceContext} from './preferences.js'

export function useAgentModePreference({initial, save, onMode, onResponse, onError}: {
  initial: AgentMode
  save?: (value: string) => Promise<PreferenceContext>
  onMode: (mode: AgentMode) => void
  onResponse: (context: PreferenceContext) => void
  onError: (error: Error) => void
}) {
  const saving = useRef(false)
  const pending = useRef<AgentMode | undefined>(undefined)
  const confirmed = useRef(initial)
  const desired = useRef(initial)

  const flush = () => {
    const target = pending.current
    if (!save || saving.current || !target) return
    if (target === confirmed.current) { pending.current = undefined; return }
    pending.current = undefined
    saving.current = true
    void save(target).then((context) => {
      onResponse(context)
      confirmed.current = context.agentMode
      if (!pending.current) {
        desired.current = context.agentMode
        onMode(context.agentMode)
      }
    }).catch((reason: unknown) => {
      if (!pending.current) {
        desired.current = confirmed.current
        onMode(confirmed.current)
      }
      onError(reason as Error)
    }).finally(() => {
      saving.current = false
      flush()
    })
  }
  const queue = (mode: AgentMode) => {
    desired.current = mode
    pending.current = mode
    onMode(mode)
    flush()
  }
  const sync = (mode: AgentMode) => {
    confirmed.current = mode
    desired.current = mode
    pending.current = undefined
    onMode(mode)
  }
  const accept = (mode: AgentMode) => {
    if (!saving.current && !pending.current) sync(mode)
  }

  return {accept, current: desired, queue, sync}
}
