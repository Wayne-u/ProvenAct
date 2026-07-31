import { Check, ChevronDown, ChevronLeft, ChevronRight } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { ModelProfile } from '../../shared/types'

export type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'
const levels: ThinkingEffort[] = ['off', 'low', 'medium', 'high', 'xhigh', 'max']
const labels: Record<ThinkingEffort, string> = { off: '关', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最大' }
const providerLabels: Record<string, string> = {
  ollama: 'Ollama',
  openai: 'OpenAI',
  deepseek: 'DeepSeek',
  siliconflow: 'SiliconFlow',
  opencode_go: 'OpenCode Go',
  openai_compatible: 'OpenAI Compatible',
}

export function ComposerModelPanel({
  profiles,
  profileId,
  thinking,
  disabled,
  onProfile,
  onThinking,
}: {
  profiles: ModelProfile[]
  profileId: string
  thinking: ThinkingEffort
  disabled: boolean
  onProfile: (value: string) => void
  onThinking: (value: ThinkingEffort) => void
}) {
  const [open, setOpen] = useState(false)
  const [advanced, setAdvanced] = useState(false)
  const [draftThinking, setDraftThinking] = useState(thinking)
  const root = useRef<HTMLDivElement>(null)
  const committedThinking = useRef(thinking)
  const profile = profiles.find((item) => item.id === profileId)
  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', escape)
    }
  }, [open])
  useEffect(() => {
    setDraftThinking(thinking)
    committedThinking.current = thinking
  }, [thinking])
  const level = levels.indexOf(draftThinking)
  const commitThinking = (value: ThinkingEffort) => {
    setDraftThinking(value)
    if (value !== committedThinking.current) {
      committedThinking.current = value
      onThinking(value)
    }
  }
  return (
    <div className="composer-model" ref={root}>
      <button type="button" className="composer-model-trigger" aria-label="模型" disabled={disabled} aria-expanded={open} onClick={() => { setAdvanced(false); setOpen((value) => !value) }}>
        <span>{profile?.model || '选择模型'} <small>{labels[thinking]}</small></span><ChevronDown size={12} />
      </button>
      {open && (
        <div className="composer-model-popover">
          {advanced ? (
            <>
              <button type="button" className="composer-model-back" onClick={() => setAdvanced(false)}><ChevronLeft size={15} />高级</button>
              <div className="composer-model-list">
                {profiles.map((item) => (
                  <button type="button" key={item.id} onClick={() => { onProfile(item.id); setAdvanced(false) }}>
                    <span>
                      <strong>
                        <span className="composer-model-name">{item.model}</span>
                        {item.supports_vision && <span className="composer-vision-tag">视觉</span>}
                      </strong>
                      <small>{providerLabels[item.provider] || item.provider} · {item.name}{item.supports_vision ? ' · 视觉' : ''}</small>
                    </span>
                    {item.id === profileId && <Check size={15} />}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <>
              <button type="button" className="composer-advanced" onClick={() => setAdvanced(true)}>
                <span>高级</span><ChevronRight size={16} />
              </button>
              <div className="thinking-control">
                <div className="thinking-slider">
                  <span style={{ width: `${level * 20}%` }} />
                  <div className="thinking-dots" aria-hidden="true">{levels.map((item, index) => <i className={index <= level ? 'active' : ''} key={item} />)}</div>
                  <input
                    aria-label="Thinking 强度"
                    type="range"
                    min={0}
                    max={5}
                    step={1}
                    value={level}
                    aria-valuetext={labels[draftThinking]}
                    onChange={(event) => setDraftThinking(levels[Number(event.target.value)])}
                    onPointerUp={(event) => commitThinking(levels[Number(event.currentTarget.value)])}
                    onKeyUp={(event) => {
                      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
                        commitThinking(levels[Number(event.currentTarget.value)])
                      }
                    }}
                    onBlur={(event) => commitThinking(levels[Number(event.currentTarget.value)])}
                  />
                </div>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}
