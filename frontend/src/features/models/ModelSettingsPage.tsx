import { Bot, Database, Eye, EyeOff, Pencil, Trash2, X } from 'lucide-react'
import { type FormEvent, useRef, useState } from 'react'
import { ConfirmDialog } from '../../shared/Dialog'
import { api } from '../../shared/api'
import type { ModelProfile } from '../../shared/types'
import { PageHeader } from '../../app/AppPrimitives'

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

export function ModelSettingsPage({ profiles, refreshModelProfiles }: { profiles: ModelProfile[]; refreshModelProfiles: (force?: boolean) => Promise<void> }) {
  const emptyForm = { name: '', kind: 'chat', provider: 'ollama', base_url: 'http://localhost:11434/v1', model: '', dimensions: '', context_window: '200000', max_output_tokens: '16000', api_key: '' }
  const [form, setForm] = useState(emptyForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [deleteProfile, setDeleteProfile] = useState<ModelProfile | null>(null)
  const [showApiKey, setShowApiKey] = useState(false)
  const [localModels, setLocalModels] = useState<string[]>([])
  const [refreshingLocalModels, setRefreshingLocalModels] = useState(false)
  const editRequest = useRef(0)
  const providerUrls: Record<string, string> = { ollama: 'http://localhost:11434/v1', openai: 'https://api.openai.com/v1', deepseek: 'https://api.deepseek.com', siliconflow: 'https://api.siliconflow.cn/v1', opencode_go: 'https://opencode.ai/zen/go/v1', openai_compatible: '' }
  const save = async (e: FormEvent) => {
    e.preventDefault(); setMessage('')
    const payload = { ...form, dimensions: form.kind === 'embedding' ? Number(form.dimensions) : null, context_window: form.kind === 'chat' ? Number(form.context_window) : null, max_output_tokens: form.kind === 'chat' ? Number(form.max_output_tokens) : null, api_key: form.api_key || null }
    try {
      await api(editingId ? `/model-profiles/${editingId}` : '/model-profiles', { method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(payload) })
      setEditingId(null); setForm(emptyForm); setShowApiKey(false); await refreshModelProfiles(true)
    } catch (value) { setMessage((value as Error).message) }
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
  const test = async (id: string) => { try { const result = await api<{ ok: boolean; tools_supported?: boolean }>(`/model-profiles/${id}/test`, { method: 'POST' }); setMessage(result.ok ? `连接测试成功${result.tools_supported === false ? '，但该模型不支持 Agent Tool Call' : ''}` : '连接失败') } catch (value) { setMessage((value as Error).message) } }
  const makeDefault = async (id: string) => { await api(`/model-profiles/${id}/default`, { method: 'POST' }); await refreshModelProfiles(true) }
  const toggle = async (profile: ModelProfile) => { await api(`/model-profiles/${profile.id}`, { method: 'PATCH', body: JSON.stringify({ is_enabled: !profile.is_enabled }) }); await refreshModelProfiles(true) }
  const remove = async (profile: ModelProfile) => { try { await api(`/model-profiles/${profile.id}`, { method: 'DELETE' }); setDeleteProfile(null); await refreshModelProfiles(true) } catch (value) { setMessage((value as Error).message) } }
  const refreshLocalModels = async () => {
    setRefreshingLocalModels(true); setMessage('')
    try { setLocalModels(await api<string[]>('/local-models')) }
    catch (value) { setMessage((value as Error).message) }
    finally { setRefreshingLocalModels(false) }
  }
  const modelList = form.provider === 'opencode_go' ? 'opencode-go-models' : form.provider === 'ollama' ? 'local-models' : undefined
  const lockedBaseUrl = ['deepseek', 'opencode_go'].includes(form.provider)
  return (
    <div className="page">
      <PageHeader eyebrow="MODEL PROFILES" title="模型设置" description="统一管理本地 Ollama 与 OpenAI 兼容供应商；API Key 会保存在本机密钥存储中。" />
      <div className="settings-grid">
        <section className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">PROFILES</span><h2>已配置模型</h2><p>查看连接信息，设置默认模型并执行测试。</p></div></div>
          <div className="profile-list">
            {profiles.map((profile) => (
              <article key={profile.id} className={`profile-card ${editingId === profile.id ? 'editing' : ''} ${profile.is_enabled ? '' : 'disabled'}`}>
                <span className="profile-icon">{profile.kind === 'chat' ? <Bot size={20} /> : <Database size={20} />}</span>
                <div className="profile-details"><strong>{profile.name}{profile.is_default && <em>默认</em>}{!profile.is_enabled && <em>已禁用</em>}</strong><p>{profile.model}</p><small>{profile.provider} · {profile.base_url}{profile.dimensions ? ` · ${profile.dimensions} 维` : ''}{profile.context_window ? ` · ${profile.context_window.toLocaleString()} ctx` : ''}{profile.has_api_key ? ' · 已保存密钥' : ''}</small></div>
                <div className="profile-actions"><button onClick={() => void edit(profile)}><Pencil size={12} />编辑</button><button onClick={() => void test(profile.id)}>测试</button><button onClick={() => void toggle(profile)}>{profile.is_enabled ? '禁用' : '启用'}</button>{profile.is_enabled && !profile.is_default && <button onClick={() => void makeDefault(profile.id)}>设为默认</button>}{!profile.is_default && <button className="danger" onClick={() => setDeleteProfile(profile)}><Trash2 size={13} /></button>}</div>
              </article>
            ))}
          </div>
          {message && <div className="toast-note">{message}<button onClick={() => setMessage('')}><X size={14} /></button></div>}
        </section>
        <aside className="settings-column">
          <div className="panel-heading column-heading"><div><span className="eyebrow">CONFIGURATION</span><h2>{editingId ? '编辑模型配置' : '添加模型'}</h2><p>{editingId ? '修改当前配置与密钥。' : '连接本地或 OpenAI 兼容服务。'}</p></div></div>
          <form className="settings-form form-stack" onSubmit={save}>
            <label>供应商<select value={form.provider} onChange={(e) => { const provider = e.target.value; setForm({ ...form, provider, base_url: providerUrls[provider], model: provider === 'opencode_go' ? 'deepseek-v4-flash' : form.model, context_window: '200000', max_output_tokens: '16000' }) }}><option value="ollama">Ollama（本地）</option><option value="openai">OpenAI</option><option value="deepseek">DeepSeek</option><option value="siliconflow">SiliconFlow</option><option value="opencode_go">OpenCode Go</option><option value="openai_compatible">其他 OpenAI 兼容服务</option></select></label>
            <label>显示名称<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required /></label>
            <label>用途<select disabled={!!editingId} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}><option value="chat">对话生成</option><option value="embedding">Embedding</option></select></label>
            <label>Base URL<input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} disabled={lockedBaseUrl} required /></label>
            <label>模型名称<input list={modelList} value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} placeholder={form.provider === 'opencode_go' || form.provider === 'deepseek' ? 'deepseek-v4-flash' : 'qwen3.5:4b-rag'} required /><datalist id="opencode-go-models">{openCodeGoModels.map((model) => <option value={model} key={model} />)}</datalist><datalist id="local-models">{localModels.map((model) => <option value={model} key={model} />)}</datalist>{form.provider === 'ollama' && <button type="button" disabled={refreshingLocalModels} onClick={() => void refreshLocalModels()}>{refreshingLocalModels ? '刷新中…' : '刷新本地模型列表'}</button>}</label>
            {form.kind === 'embedding' && <label>向量维度<input type="number" value={form.dimensions} onChange={(e) => setForm({ ...form, dimensions: e.target.value })} required /></label>}
            {form.kind === 'chat' && <label>上下文窗口<input type="number" min="4096" max="2000000" value={form.context_window} onChange={(e) => setForm({ ...form, context_window: e.target.value })} required /><small>默认 200000，请按模型实际能力修改；本地与 API 模型使用同一上下文策略。</small></label>}
            {form.kind === 'chat' && <label>最大输出 Token<input type="number" min="512" max="200000" value={form.max_output_tokens} onChange={(e) => setForm({ ...form, max_output_tokens: e.target.value })} required /><small>作为回答与思考预算的模型能力上限，实际运行可提前结束。</small></label>}
            <label>API Key<div className="secret-input"><input type={showApiKey ? 'text' : 'password'} value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} placeholder={form.provider === 'ollama' ? '本地 Ollama 可留空' : '输入供应商 API Key'} /><button type="button" aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'} onClick={() => setShowApiKey((value) => !value)}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button></div></label>
            <div className="button-row">{editingId && <button type="button" onClick={cancelEdit}>取消</button>}<button className="primary wide">{editingId ? '保存修改' : '保存配置'}</button></div>
          </form>
        </aside>
      </div>
      {deleteProfile && <ConfirmDialog title="删除模型配置" description={`确定删除“${deleteProfile.name}”？`} onClose={() => setDeleteProfile(null)} onConfirm={() => void remove(deleteProfile)} />}
    </div>
  )
}
