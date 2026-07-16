import { useEffect, useState } from 'react'
import { Modal } from '../../app/AppPrimitives'
import { api } from '../../shared/api'
import type { ProjectShellPolicy } from '../../shared/types'

export function ShellPolicyDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const [snapshot, setSnapshot] = useState<ProjectShellPolicy | null>(null)
  const [raw, setRaw] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    api<ProjectShellPolicy>(`/projects/${projectId}/shell-policy`)
      .then((value) => {
        if (!active) return
        setSnapshot(value)
        setRaw(value.raw)
      })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [projectId])

  const save = async () => {
    if (!snapshot || busy) return
    setError('')
    let policy: unknown
    try { policy = JSON.parse(raw) }
    catch { setError('请输入有效的 JSON'); return }
    setBusy(true)
    try {
      const updated = await api<ProjectShellPolicy>(`/projects/${projectId}/shell-policy`, {
        method: 'PUT',
        body: JSON.stringify({ policy, expected_sha256: snapshot.file_sha256 }),
      })
      setSnapshot(updated)
      setRaw(updated.raw)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  const reset = async () => {
    if (!snapshot || busy) return
    setBusy(true); setError('')
    try {
      const updated = await api<ProjectShellPolicy>(`/projects/${projectId}/shell-policy?expected_sha256=${snapshot.file_sha256}`, { method: 'DELETE' })
      setSnapshot(updated)
      setRaw(updated.raw)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  return (
    <Modal className="shell-policy-modal" title="Shell 策略" onClose={() => { if (!busy) onClose() }}>
      {!snapshot && !error && <p className="dialog-description">正在读取项目策略…</p>}
      {snapshot && <>
        <div className={`shell-policy-status ${snapshot.status}`}>
          <strong>{snapshot.status === 'valid' ? 'Shell 可用' : 'Shell 已禁用'}</strong>
          <span>{snapshot.source === 'default' ? '当前使用内置默认策略' : snapshot.path}</span>
        </div>
        {snapshot.errors.map((message) => <p className="tool-error" key={message}>{message}</p>)}
        <label className="shell-policy-editor">
          策略 JSON
          <textarea aria-label="策略 JSON" spellCheck={false} disabled={busy} value={raw} onChange={(event) => setRaw(event.target.value)} />
        </label>
        <p className="dialog-description">规则按声明顺序匹配，最后命中生效。无效配置只禁用当前项目的 Shell，不影响文件工具和知识库。</p>
      </>}
      {error && <p className="tool-error" role="alert">{error}</p>}
      <div className="dialog-actions">
        <button type="button" disabled={!snapshot || busy || snapshot.source === 'default'} onClick={() => void reset()}>恢复默认</button>
        <button className="primary" type="button" disabled={!snapshot || busy} onClick={() => void save()}>{busy ? '正在保存…' : '保存策略'}</button>
      </div>
    </Modal>
  )
}
