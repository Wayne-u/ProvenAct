import { Eye, EyeOff, KeyRound, Network, Trash2 } from 'lucide-react'
import { type ClipboardEvent, type KeyboardEvent, useEffect, useState } from 'react'
import { api } from '../../shared/api'
import type { NetworkProviderConfig, NetworkProviderTestResult } from '../../shared/types'

function ProviderCard({ provider, onChanged }: {
  provider: NetworkProviderConfig
  onChanged: (provider: NetworkProviderConfig) => void
}) {
  const [draftKey, setDraftKey] = useState('')
  const [revealedKey, setRevealedKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [editingKey, setEditingKey] = useState(!provider.configured)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [testResult, setTestResult] = useState('')

  const update = async (input: { enabled: boolean; api_key?: string; clear_api_key?: boolean }) => {
    if (busy) return
    setBusy(true); setError('')
    setTestResult('')
    try {
      const updated = await api<NetworkProviderConfig>(`/network/providers/${provider.provider}`, {
        method: 'PUT',
        body: JSON.stringify(input),
      })
      setDraftKey('')
      setRevealedKey('')
      setShowKey(false)
      setEditingKey(false)
      onChanged(updated)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const toggleKeyVisibility = async () => {
    if (showKey) { setShowKey(false); return }
    if (editingKey) { setShowKey(true); return }
    if (revealedKey) { setShowKey(true); return }
    if (!provider.configured || busy) return
    setBusy(true); setError('')
    try {
      const secret = await api<{ api_key: string }>(`/network/providers/${provider.provider}/api-key`)
      setRevealedKey(secret.api_key)
      setShowKey(true)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const test = async () => {
    if (busy) return
    setBusy(true); setError(''); setTestResult('')
    try {
      const result = await api<NetworkProviderTestResult>(`/network/providers/${provider.provider}/test`, { method: 'POST' })
      setTestResult(`连接正常 · ${result.latency_ms} ms · ${result.result_count} 条结果`)
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }
  const beginKeyEntry = (value: string) => {
    setEditingKey(true)
    setDraftKey(value)
    setShowKey(false)
    setRevealedKey('')
  }
  const handleMaskedKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (editingKey || busy || event.ctrlKey || event.metaKey || event.altKey) return
    if (event.key.length === 1) {
      event.preventDefault()
      beginKeyEntry(event.key)
    } else if (event.key === 'Backspace' || event.key === 'Delete') {
      event.preventDefault()
      beginKeyEntry('')
    }
  }
  const handleMaskedPaste = (event: ClipboardEvent<HTMLInputElement>) => {
    if (editingKey || busy) return
    event.preventDefault()
    beginKeyEntry(event.clipboardData.getData('text'))
  }

  const visibleKey = editingKey
    ? draftKey
    : showKey
      ? revealedKey
      : '•'.repeat(provider.api_key_length)
  return <article className="network-provider-card">
    <header>
      <span className="profile-icon"><Network size={19} /></span>
      <div className="network-provider-summary">
        <strong>{provider.display_name}</strong>
        <p>{provider.configured ? 'API Key 已安全保存' : '尚未配置 API Key'}</p>
        <small>{provider.updated_at ? `更新于 ${new Date(provider.updated_at).toLocaleString()}` : '尚未保存配置'}</small>
      </div>
      <button type="button" role="switch" className="toggle-switch" aria-label={`${provider.enabled ? '禁用' : '启用'} ${provider.display_name}`} aria-checked={provider.enabled} disabled={busy} onClick={() => void update({ enabled: !provider.enabled })}><span /></button>
    </header>
    <div className="network-provider-body">
      <label className="network-key-field">
        <span>API Key</span>
        <div className="secret-input">
          <input aria-label={`${provider.display_name} API Key`} type={showKey ? 'text' : 'password'} value={visibleKey} readOnly={!editingKey} disabled={busy} placeholder="输入 API Key" onChange={(event) => setDraftKey(event.target.value)} onKeyDown={handleMaskedKeyDown} onPaste={handleMaskedPaste} />
          <button type="button" disabled={busy || !provider.configured && !editingKey} aria-label={showKey ? '隐藏 API Key' : '显示 API Key'} onMouseDown={(event) => event.preventDefault()} onClick={() => void toggleKeyVisibility()}>{showKey ? <EyeOff size={16} /> : <Eye size={16} />}</button>
        </div>
      </label>
      <div className="network-provider-actions">
        {!editingKey
          ? <button className="primary" type="button" disabled={busy} onClick={() => { setEditingKey(true); setDraftKey(''); setShowKey(false) }}><KeyRound size={14} />{provider.configured ? '替换 Key' : '设置 Key'}</button>
          : <><button className="primary" type="button" disabled={busy || !draftKey.trim()} onClick={() => void update({ enabled: provider.enabled, api_key: draftKey.trim() })}><KeyRound size={14} />{busy ? '保存中…' : '保存 Key'}</button>{provider.configured && <button type="button" disabled={busy} onClick={() => { setEditingKey(false); setDraftKey(''); setShowKey(false) }}>取消</button>}</>}
        {provider.configured && <button type="button" disabled={busy} onClick={() => void test()}>测试连接</button>}
        {provider.configured && <button className="danger" type="button" disabled={busy} onClick={() => void update({ enabled: provider.enabled, clear_api_key: true })}><Trash2 size={14} />清除</button>}
      </div>
      {testResult && <p className="network-provider-result">{testResult}</p>}
      {error && <p className="tool-error" role="alert">{error}</p>}
    </div>
  </article>
}

export function NetworkProviderPanel() {
  const [providers, setProviders] = useState<NetworkProviderConfig[]>([])
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    api<NetworkProviderConfig[]>('/network/providers')
      .then((items) => { if (active) setProviders(items) })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [])

  const changed = (provider: NetworkProviderConfig) => {
    setProviders((current) => current.map((item) => item.provider === provider.provider ? provider : item))
  }

  return <section className="network-provider-settings">
    <header><span className="eyebrow">WEB PROVIDERS</span><h2>联网搜索供应商</h2><p>Key 只保存在本机密钥存储中。项目可独立选择已启用的搜索供应商。</p></header>
    {error && <p className="tool-error" role="alert">{error}</p>}
    <div className="network-provider-list">
      {providers.map((provider) => <ProviderCard key={provider.provider} provider={provider} onChanged={changed} />)}
    </div>
  </section>
}
