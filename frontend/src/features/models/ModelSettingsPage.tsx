import { Bot, Database, Eye, EyeOff, Pencil, Power, Trash2, X } from 'lucide-react'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import { ConfirmDialog } from '../../shared/Dialog'
import { api } from '../../shared/api'
import type { Health, ModelProfile, RagRuntime } from '../../shared/types'
import { PageHeader } from '../../app/AppPrimitives'
import { NetworkProviderPanel } from '../network/NetworkProviderPanel'

const openCodeGoModels = [
  'glm-5.2',
  'glm-5.1',
  'kimi-k2.7-code',
  'kimi-k2.6',
  'deepseek-v4-pro',
  'deepseek-v4-flash',
  'mimo-v2.5',
  'mimo-v2.5-pro',
]

export function ModelSettingsPage({ profiles, refreshModelProfiles, health }: { profiles: ModelProfile[]; refreshModelProfiles: (force?: boolean) => Promise<void>; health?: Health | null }) {
  const emptyForm = { name: '', kind: 'chat', provider: 'ollama', base_url: 'http://localhost:11434/v1', model: '', dimensions: '', context_window: '200000', max_output_tokens: '16000', api_key: '' }
  const [form, setForm] = useState(emptyForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [deleteProfile, setDeleteProfile] = useState<ModelProfile | null>(null)
  const [showApiKey, setShowApiKey] = useState(false)
  const [localModels, setLocalModels] = useState<string[]>([])
  const [refreshingLocalModels, setRefreshingLocalModels] = useState(false)
  const [busyAction, setBusyAction] = useState('')
  const [ragRuntime, setRagRuntime] = useState<RagRuntime | null>(null)
  const [settingsTab, setSettingsTab] = useState<'models' | 'network'>('models')
  const editRequest = useRef(0)
  const busyActionRef = useRef('')
  const providerUrls: Record<string, string> = { ollama: 'http://localhost:11434/v1', openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com', siliconflow: 'https://api.siliconflow.cn/v1', opencode_go: 'https://opencode.ai/zen/go/v1', openai_compatible: '' }
  useEffect(() => {
    if (!health) return
    setRagRuntime({ enabled: health.rag_enabled, auto_start: health.rag_auto_start, state: health.rag_state, error: health.rag_error, embedding_ready: health.embedding_ready, reranker_ready: health.reranker_ready })
  }, [health])
  const performAction = async (key: string, action: () => Promise<void>) => {
    if (busyActionRef.current) return
    busyActionRef.current = key
    setBusyAction(key)
    setMessage('')
    try { await action() }
    catch (value) { setMessage((value as Error).message) }
    finally { busyActionRef.current = ''; setBusyAction('') }
  }
  const refreshAfterMutation = async (success: string) => {
    try { await refreshModelProfiles(true) }
    catch (value) { setMessage(`${success}，但列表刷新失败：${(value as Error).message}`) }
  }
  const save = async (e: FormEvent) => {
    e.preventDefault()
    const payload = { ...form, dimensions: form.kind === 'embedding' ? Number(form.dimensions) : null, context_window: form.kind === 'chat' ? Number(form.context_window) : null, max_output_tokens: form.kind === 'chat' ? Number(form.max_output_tokens) : null, api_key: form.api_key || null }
    await performAction('save', async () => {
      await api(editingId ? `/model-profiles/${editingId}` : '/model-profiles', { method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })
      setEditingId(null); setForm(emptyForm); setShowApiKey(false)
      await refreshAfterMutation('模型配置已保存')
    })
  }
  const edit = async (profile: ModelProfile) => {
    const request = ++editRequest.current
    setEditingId(profile.id)
    setForm({ name: profile.name, kind: profile.kind, provider: profile.provider, base_url: profile.base_url, model: profile.model, dimensions: profile.dimensions?.toString() || '', context_window: profile.context_window?.toString() || '200000', max_output_tokens: profile.max_output_tokens?.toString() || '16000', api_key: '' })
    setShowApiKey(false)
    setMessage('')
    try {
      const secret = await api<{ api_key: string }>(`/model-profiles/${profile.id}/api-key`)
      if (editRequest.current === request) setForm((current) => ({ ...current, api_key: secret.api_key }))
    } catch (value) {
      if (editRequest.current === request) setMessage(`API Key 加载失败：${(value as Error).message}`)
    }
  }
  const cancelEdit = () => { editRequest.current += 1; setEditingId(null); setForm(emptyForm); setShowApiKey(false) }
  const test = (id: string) => performAction(`test:${id}`, async () => {
    const result = await api<{ ok: boolean; tools_supported?: boolean }>(`/model-profiles/${id}/test`, { method: 'POST' })
    setMessage(result.ok ? `连接测试成功${result.tools_supported === false ? '，但该模型不支持 Agent Tool Call' : ''}` : '连接失败')
  })
  const makeDefault = (id: string) => performAction(`default:${id}`, async () => {
    await api(`/model-profiles/${id}/default`, { method: 'POST' })
    await refreshAfterMutation('默认模型已更新')
  })
  const toggle = (profile: ModelProfile) => performAction(`toggle:${profile.id}`, async () => {
    await api(`/model-profiles/${profile.id}`, { method: 'PATCH', body: JSON.stringify({ is_enabled: !profile.is_enabled }) })
    await refreshAfterMutation(`模型已${profile.is_enabled ? '禁用' : '启用'}`)
  })
  const remove = (profile: ModelProfile) => performAction(`delete:${profile.id}`, async () => {
    await api(`/model-profiles/${profile.id}`, { method: 'DELETE' })
    setDeleteProfile(null)
    await refreshAfterMutation('模型配置已删除')
  })
  const refreshLocalModels = async () => {
    setRefreshingLocalModels(true); setMessage('')
    try { setLocalModels(await api<string[]>('/local-models')) }
    catch (value) { setMessage((value as Error).message) }
    finally { setRefreshingLocalModels(false) }
  }
  const toggleRag = () => performAction('rag-runtime', async () => {
    const enabled = !(ragRuntime?.enabled ?? false)
    const runtime = await api<RagRuntime>('/rag-runtime', { method: 'PUT', body: JSON.stringify({ enabled }) })
    setRagRuntime(runtime)
    setMessage(enabled ? 'RAG 正在启动' : 'RAG 已关闭并释放模型')
  })
  const ragStateLabel: Record<string, string> = { disabled: '已关闭', starting: '正在启动', warming_embedding: '正在加载 Embedding', warming_reranker: '正在加载 Reranker', ready: '已就绪', unavailable: '配置不可用', failed: '启动失败', stopping: '正在关闭' }
  const modelList = form.provider === 'opencode_go' ? 'opencode-go-models' : form.provider === 'ollama' ? 'local-models' : undefined
  const lockedBaseUrl = ['deepseek', 'opencode_go'].includes(form.provider)
  return (
    <div className="page">
      <PageHeader eyebrow="PROVIDERS" title="供应商设置" description="统一管理模型与联网搜索供应商；API Key 会保存在本机密钥存储中。" />
      <div className="provider-settings-tabs">
        <button type="button" aria-pressed={settingsTab === 'models'} onClick={() => setSettingsTab('models')}>模型</button>
        <button type="button" aria-pressed={settingsTab === 'network'} onClick={() => setSettingsTab('network')}>联网</button>
      </div>
      {settingsTab === 'models' ? <>
      <section className="runtime-card">
        <span className="profile-icon"><Power size={20} /></span>
        <div><strong>RAG 检索增强</strong><p>{ragStateLabel[ragRuntime?.state || 'disabled'] || ragRuntime?.state}</p><small>{ragRuntime?.auto_start ? '服务启动时自动启用' : '服务启动时保持关闭'}{ragRuntime?.error ? ` · ${ragRuntime.error}` : ''}</small></div>
        <button className={ragRuntime?.enabled ? '' : 'primary'} disabled={Boolean(busyAction)} aria-pressed={Boolean(ragRuntime?.enabled)} onClick={() => void toggleRag()}>{busyAction === 'rag-runtime' ? '处理中…' : ragRuntime?.enabled ? '关闭 RAG' : '启用 RAG'}</button>
      </section>
      <div className="settings-grid">
        <section className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">PROFILES</span><h2>已配置模型</h2><p>查看连接信息，设置默认模型并执行测试。</p></div></div>
          <div className="profile-list">
            {profiles.map((profile) => (
              <article key={profile.id} className={`profile-card ${editingId === profile.id ? 'editing' : ''} ${profile.is_enabled ? '' : 'disabled'}`}>
                <span className="profile-icon">{profile.kind === 'chat' ? <Bot size={20} /> : <Database size={20} />}</span>
                <div className="profile-details"><strong>{profile.name}{profile.is_default && <em>默认</em>}{!profile.is_enabled && <em>已禁用</em>}</strong><p>{profile.model}</p><small>{profile.provider} · {profile.base_url}{profile.dimensions ? ` · ${profile.dimensions} 维` : ''}{profile.context_window ? ` · ${profile.context_window.toLocaleString()} ctx` : ''}{profile.has_api_key ? ' · 已保存密钥' : ''}</small></div>
                <div className="profile-actions"><button disabled={Boolean(busyAction)} onClick={() => void edit(profile)}><Pencil size={12} />编辑</button><button disabled={Boolean(busyAction)} onClick={() => void test(profile.id)}>测试</button><button disabled={Boolean(busyAction)} onClick={() => void toggle(profile)}>{profile.is_enabled ? '禁用' : '启用'}</button>{profile.is_enabled && !profile.is_default && <button disabled={Boolean(busyAction)} onClick={() => void makeDefault(profile.id)}>设为默认</button>}{!profile.is_default && <button className="danger" disabled={Boolean(busyAction)} onClick={() => { setMessage(''); setDeleteProfile(profile) }}><Trash2 size={13} /></button>}</div>
              </article>
            ))}
          </div>
          {message && <div className="toast-note">{message}<button onClick={() => setMessage('')}><X size={14} /></button></div>}
        </section>
        <aside className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">CONFIGURATION</span><h2>{editingId ? '编辑模型配置' : '添加模型'}</h2><p>{editingId ? '修改当前配置与密钥。' : '连接本地或 OpenAI 兼容服务。'}</p></div></div>
          <form className="settings-form form-stack" onSubmit={save}>
            <label>供应商<select value={form.provider} onChange={(e) => { const provider = e.target.value; setForm({ ...form, provider, base_url: providerUrls[provider], model: provider === 'opencode_go' ? 'deepseek-v4-flash' : form.model, context_window: '200000', max_output_tokens: provider === 'opencode_go' || provider === 'deepseek' ? '64000' : '16000' }) }}><option value="ollama">Ollama（本地）</option><option value="openai">OpenAI</option><option value="deepseek">DeepSeek</option><option value="siliconflow">SiliconFlow</option><option value="opencode_go">OpenCode Go</option><option value="openai_compatible">其他 OpenAI 兼容服务</option></select></label>
            <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required /></label>
            <label>用途<select disabled={!!editingId} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="chat">对话生成</option><option value="embedding">Embedding</option></select></label>
            <label>Base URL<input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} disabled={lockedBaseUrl} required /></label>
            <label>模型名称<input list={modelList} value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder={form.provider === 'opencode_go' || form.provider === 'deepseek' ? 'deepseek-v4-flash' : 'qwen3.5:4b-rag'} required /><datalist id="opencode-go-models">{openCodeGoModels.map((model) => <option value={model} key={model} />)}</datalist><datalist id="local-models">{localModels.map((model) => <option value={model} key={model} />)}</datalist>{form.provider === 'ollama' && <button type="button" disabled={refreshingLocalModels} onClick={() => void refreshLocalModels()}>{refreshingLocalModels ? '刷新中…' : '刷新本地模型列表'}</button>}</label>
            {form.kind === 'embedding' && <label>向量维度<input type="number" value={form.dimensions} onChange={(e) => setForm({ ...form, dimensions: e.target.value })} required /></label>}
            {form.kind === 'chat' && <label>上下文窗口<input type="number" min="4096" max="2000000" value={form.context_window} onChange={(e) => setForm({ ...form, context_window: e.target.value })} required /><small>默认 200000，请按模型实际能力修改；本地与 API 模型使用同一上下文策略。</small></label>}
            {form.kind === 'chat' && <label>最大输出 Token<input type="number" min="512" max="200000" value={form.max_output_tokens} onChange={(e) => setForm({ ...form, max_output_tokens: e.target.value })} required /><small>作为回答与思考预算的模型能力上限，实际运行可提前结束。</small></label>}
            <label>API Key<div className="secret-input"><input type={showApiKey ? 'text' : 'password'} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} placeholder={form.provider === 'ollama' ? '本地 Ollama 可留空' : '输入供应商 API Key'} /><button type="button" aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'} onClick={() => setShowApiKey((value) => !value)}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button></div></label>
            <div className="button-row">{editingId && <button type="button" disabled={Boolean(busyAction)} onClick={cancelEdit}>取消</button>}<button className="primary wide" disabled={Boolean(busyAction)}>{busyAction === 'save' ? '正在保存…' : editingId ? '保存修改' : '保存配置'}</button></div>
          </form>
        </aside>
      </div>
      {deleteProfile && <ConfirmDialog title="删除模型配置" description={`确定删除“${deleteProfile.name}”？`} busy={busyAction === `delete:${deleteProfile.id}`} error={message} onClose={() => { if (!busyAction) setDeleteProfile(null) }} onConfirm={() => void remove(deleteProfile)} />}
      </> : <NetworkProviderPanel />}
    </div>
  )
}
