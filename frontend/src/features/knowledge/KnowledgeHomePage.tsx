import { Activity, ArrowRight, BookOpen, Check, CircleAlert, CircleMinus, Database, HardDrive, LoaderCircle, Plus, Trash2 } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ConfirmDialog } from '../../shared/Dialog'
import { api } from '../../shared/api'
import type { Health, KnowledgeBase } from '../../shared/types'
import { ErrorNote, Modal, PageHeader } from '../../app/AppPrimitives'
import type { KnowledgeBasesLoadState } from '../../app/AppContext'

interface KnowledgeHomePageProps {
  knowledgeBases: KnowledgeBase[]
  loadState: KnowledgeBasesLoadState
  upsertKnowledgeBase: (knowledgeBase: KnowledgeBase) => void
  removeKnowledgeBase: (knowledgeBaseId: string) => void
  health: Health | null
}

export function KnowledgeHomePage({ knowledgeBases, loadState, upsertKnowledgeBase, removeKnowledgeBase, health }: KnowledgeHomePageProps) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [error, setError] = useState('')
  const [creating, setCreating] = useState(false)
  const navigate = useNavigate()

  const create = async (event: FormEvent) => {
    event.preventDefault()
    if (creating) return
    setCreating(true)
    setError('')
    try {
      const kb = await api<KnowledgeBase>('/knowledge-bases', {
        method: 'POST', body: JSON.stringify({ name, description }),
      })
      upsertKnowledgeBase(kb)
      setShowCreate(false)
      navigate(`/knowledge-bases/${kb.id}/documents`)
    } catch (value) { setError((value as Error).message) } finally { setCreating(false) }
  }

  return (
    <div className="page">
      <PageHeader eyebrow="LOCAL KNOWLEDGE" title="你的本地知识工作台" description="导入资料，检查检索证据，再让模型有据可查地回答。" actions={<button className="primary" onClick={() => { setError(''); setShowCreate(true) }}><Plus size={17} />新建知识库</button>} />
      <section className="hero-grid">
        <div className="hero-card">
          <div className="hero-copy"><span className="pill"><HardDrive size={14} />数据留在本机</span><h2>让散落的资料，<br />变成可靠的答案。</h2><p>文档解析、向量索引、对话记录和评测结果都保存在当前设备。</p></div>
          <div className="hero-orbit"><Database size={46} /><span className="orbit orbit-one" /><span className="orbit orbit-two" /></div>
        </div>
        <div className="health-card">
          <div className="card-heading"><span>运行状态</span><Activity size={18} /></div>
          <StatusRow label="元数据库" value={!health ? '正在读取' : health.database ? '正常' : '异常'} tone={!health ? 'pending' : health.database ? 'ok' : 'error'} />
          <StatusRow
            label="Ollama"
            value={!health ? '正在读取' : health.ollama ? '已连接' : health.ollama_enabled ? '连接失败' : '未启用'}
            tone={!health ? 'pending' : health.ollama ? 'ok' : health.ollama_enabled ? 'error' : 'inactive'}
          />
          <StatusRow label="对话模型" value={!health ? '正在读取' : health.chat_model || '未配置'} tone={!health ? 'pending' : health.chat_model ? 'ok' : 'inactive'} />
          <StatusRow label="Embedding" value={!health ? '正在读取' : health.embedding_model || '未配置'} tone={!health ? 'pending' : health.embedding_model ? 'ok' : 'inactive'} />
          <StatusRow label="RAG Runtime" {...ragStatus(health?.rag_state)} />
        </div>
      </section>
      <section className="section-block">
        <div className="section-title"><div><span className="eyebrow">LIBRARIES</span><h2>知识库</h2></div><span className="muted">{loadState.status === 'ready' ? `${knowledgeBases.length} 个` : '—'}</span></div>
        {loadState.status === 'loading' ? (
          <div className="blank-canvas compact" role="status"><LoaderCircle className="spin" /><p>正在读取知识库…</p></div>
        ) : loadState.status === 'error' ? (
          <ErrorNote>{loadState.message}</ErrorNote>
        ) : knowledgeBases.length ? (
          <div className="kb-grid">
            {knowledgeBases.map((kb) => <KnowledgeCard key={kb.id} kb={kb} removeKnowledgeBase={removeKnowledgeBase} />)}
          </div>
        ) : (
          <button className="empty-state" onClick={() => { setError(''); setShowCreate(true) }}><span className="empty-icon"><BookOpen /></span><strong>创建第一个知识库</strong><small>从 PDF、Office 文档、Markdown、代码或网页开始</small></button>
        )}
      </section>
      {showCreate && (
        <Modal title="新建知识库" onClose={() => { if (!creating) setShowCreate(false) }}>
          <form onSubmit={create} className="form-stack">
            <label>名称<input autoFocus disabled={creating} value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：产品与技术资料" required /></label>
            <label>说明<textarea disabled={creating} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="这个知识库包含什么？" /></label>
            {error && <ErrorNote>{error}</ErrorNote>}
            <button className="primary wide" type="submit" disabled={creating}>{creating ? '正在创建…' : '创建并开始导入'}<ArrowRight size={17} /></button>
          </form>
        </Modal>
      )}
    </div>
  )
}
type StatusTone = 'ok' | 'inactive' | 'pending' | 'error'

function ragStatus(state?: string): { value: string; tone: StatusTone } {
  if (!state) return { value: '正在读取', tone: 'pending' }
  const labels: Record<string, string> = {
    disabled: '已关闭',
    starting: '正在启动',
    warming_embedding: '正在加载 Embedding',
    warming_reranker: '正在加载 Reranker',
    ready: '已就绪',
    unavailable: '配置不可用',
    failed: '启动失败',
    stopping: '正在关闭',
  }
  if (state === 'ready') return { value: labels[state], tone: 'ok' }
  if (state === 'disabled') return { value: labels[state], tone: 'inactive' }
  if (state === 'starting' || state.startsWith('warming_') || state === 'stopping') return { value: labels[state] || state, tone: 'pending' }
  return { value: labels[state] || state, tone: 'error' }
}

function StatusRow({ label, value, tone }: { label: string; value: string; tone: StatusTone }) {
  const icon = tone === 'ok'
    ? <Check size={13} />
    : tone === 'inactive'
      ? <CircleMinus size={13} />
      : tone === 'pending'
        ? <LoaderCircle className="spin" size={13} />
        : <CircleAlert size={13} />
  return <div className="status-row"><span>{label}</span><strong className={`status-value status-${tone}`} data-state={tone}>{icon}{value}</strong></div>
}

function KnowledgeCard({ kb, removeKnowledgeBase }: { kb: KnowledgeBase; removeKnowledgeBase: (knowledgeBaseId: string) => void }) {
  const [confirming, setConfirming] = useState(false)
  const [deleteError, setDeleteError] = useState('')
  const [deleting, setDeleting] = useState(false)
  const remove = async () => {
    if (deleting) return
    setDeleting(true); setDeleteError('')
    try {
      await api(`/knowledge-bases/${kb.id}`, { method: 'DELETE' })
      removeKnowledgeBase(kb.id)
      setConfirming(false)
    } catch (reason) {
      setDeleteError((reason as Error).message)
    } finally {
      setDeleting(false)
    }
  }
  return (
    <article className="kb-card">
      <Link className="kb-card-link" to={`/knowledge-bases/${kb.id}/documents`}>
        <div className="kb-card-top"><span className="kb-avatar">{kb.name.slice(0, 1)}</span></div>
        <h3>{kb.name}</h3><p>{kb.description || '尚未添加说明'}</p>
      </Link>
      <div className="kb-card-foot"><span>全局资料模块</span><time>{new Date(kb.updated_at).toLocaleDateString()}</time></div>
      <button className="icon-button danger kb-delete" title="删除知识库" onClick={() => { setDeleteError(''); setConfirming(true) }}><Trash2 size={16} /></button>
      {confirming && <ConfirmDialog title="删除知识库" description={`确定删除“${kb.name}”及其中的全部资料和索引？此操作无法撤销。`} error={deleteError} busy={deleting} onClose={() => setConfirming(false)} onConfirm={() => void remove()} />}
    </article>
  )
}
