import { ShieldAlert } from 'lucide-react'
import { useState } from 'react'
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
}

export function ApprovalCard({ approval, onDecision }: {
  approval: ToolApproval
  onDecision: (decision: 'approve' | 'reject') => Promise<void>
}) {
  const [submitting, setSubmitting] = useState(false)
  const decide = async (decision: 'approve' | 'reject') => {
    setSubmitting(true)
    try {
      await onDecision(decision)
    } finally {
      setSubmitting(false)
    }
  }
  return (
    <section className="approval-card">
      <header><ShieldAlert size={17} /><div><strong>命令需要批准</strong><small>{approval.reason}</small></div></header>
      <dl>
        <div><dt>argv</dt><dd><code>{JSON.stringify(approval.argv)}</code></dd></div>
        <div><dt>cwd</dt><dd><code>{approval.cwd}</code></dd></div>
        <div><dt>风险</dt><dd>{approval.risk_types.map((item) => riskLabels[item] || item).join('、')}</dd></div>
        <div><dt>目标</dt><dd>{approval.targets.length ? approval.targets.join('、') : '当前工作区'}</dd></div>
        <div><dt>复用范围</dt><dd>{approval.rule_scope}</dd></div>
      </dl>
      <div><button type="button" disabled={submitting} onClick={() => void decide('reject')}>拒绝</button><button type="button" className="primary" disabled={submitting} onClick={() => void decide('approve')}>批准本次规则</button></div>
    </section>
  )
}
