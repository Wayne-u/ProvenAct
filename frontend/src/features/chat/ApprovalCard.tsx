import { ShieldAlert } from 'lucide-react'
import { useRef, useState } from 'react'
import type { ToolApproval } from '../../shared/types'

const riskLabels: Record<string, string> = {
  network: '联网',
  installation: '安装或卸载',
  destructive: '删除或覆盖',
  git_mutation: 'Git 修改',
  git_publish: 'Git 发布',
  history_rewrite: '历史重写',
  privilege: '提权',
  service_control: '服务控制',
  outside_workspace: '工作区外路径',
  unknown_program: '未知程序或操作',
  opaque_execution: '不透明执行',
  shell_rule: 'Shell 规则',
  doom_loop: '重复调用',
}
const permissionLabels: Record<string, string> = {
  shell: '运行命令',
  external_directory_read: '读取外部路径',
  external_directory_write: '写入外部路径',
  doom_loop: '继续重复调用',
}

export function ApprovalCard({ approval, onDecision, disabled = false }: {
  approval: ToolApproval
  onDecision: (decision: 'once' | 'conversation' | 'reject') => Promise<void>
  disabled?: boolean
}) {
  const commandApproval = approval.tool_name === 'shell'
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const submitLock = useRef(false)
  const decide = async (decision: 'once' | 'conversation' | 'reject') => {
    if (submitLock.current) return
    submitLock.current = true
    setSubmitting(true)
    setError('')
    try {
      await onDecision(decision)
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      submitLock.current = false
      setSubmitting(false)
    }
  }
  return (
    <section className="approval-card">
      <header><ShieldAlert size={17} /><div><strong>{commandApproval ? '命令' : '工具'}需要批准</strong><small>{approval.reason}</small></div></header>
      <dl>
        {commandApproval && <div><dt>命令</dt><dd><code>{approval.command}</code></dd></div>}
        {commandApproval && <div><dt>cwd</dt><dd><code>{approval.cwd}</code></dd></div>}
        <div><dt>风险</dt><dd>{approval.risk_types.map((item) => riskLabels[item] || item).join('、')}</dd></div>
        <div><dt>目标</dt><dd>{approval.targets.length ? approval.targets.join('、') : '当前工作区'}</dd></div>
        <div><dt>权限</dt><dd>{approval.permission_requests.map((item) => permissionLabels[item.permission] || item.permission).join('、')}</dd></div>
        {approval.permission_requests.some((item) => item.always_patterns.length > 0) && <div><dt>聊天授权</dt><dd>{approval.permission_requests.flatMap((item) => item.always_patterns).join('、')}</dd></div>}
      </dl>
      {error && <p className="tool-error">提交审批失败：{error}</p>}
      <div><button type="button" disabled={submitting || disabled} onClick={() => void decide('reject')}>拒绝</button><button type="button" disabled={submitting || disabled || !approval.can_grant_conversation} onClick={() => void decide('conversation')}>当前聊天始终允许</button><button type="button" className="primary" disabled={submitting || disabled} onClick={() => void decide('once')}>仅本次</button></div>
    </section>
  )
}
