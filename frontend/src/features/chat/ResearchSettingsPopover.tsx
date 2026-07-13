import type { ModelProfile } from '../../shared/types'

export interface ResearchPreferences {
  parallel: number
  tools: number
}

export function ResearchSettingsPopover({
  open,
  profile,
  value,
  onChange,
}: {
  open: boolean
  profile?: ModelProfile
  value: ResearchPreferences
  onChange: (value: ResearchPreferences) => void
}) {
  if (!open) return null
  const local = profile?.is_local === true
  return (
    <div className="research-settings" role="dialog" aria-label="深度研究设置">
      <strong>深度研究设置</strong>
      <label>
        <span>并发 Agent</span>
        <select
          aria-label="并发 Agent"
          value={local ? 1 : value.parallel}
          disabled={local}
          onChange={(event) => onChange({ ...value, parallel: Number(event.target.value) })}
        >
          {[1, 2, 3].map((count) => <option key={count} value={count}>{count}</option>)}
        </select>
        <small>{local ? '本地模型固定串行执行' : '远程模型最多并行 3 个研究步骤'}</small>
      </label>
      <label>
        <span>工具动作上限</span>
        <input
          aria-label="工具动作上限"
          type="number"
          min={16}
          max={64}
          value={value.tools}
          onChange={(event) => onChange({ ...value, tools: Math.max(16, Math.min(64, Number(event.target.value) || 16)) })}
        />
        <small>允许 16～64；证据充分时会提前结束</small>
      </label>
    </div>
  )
}
