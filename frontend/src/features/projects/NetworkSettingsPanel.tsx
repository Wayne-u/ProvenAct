import { ExternalLink } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import type { ProjectNetworkSettings } from '../../shared/types'

export function NetworkSettingsPanel({ projectId }: { projectId: string }) {
  const [settings, setSettings] = useState<ProjectNetworkSettings | null>(null)
  const [blockedDomains, setBlockedDomains] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    setError('')
    api<ProjectNetworkSettings>(`/projects/${projectId}/network`)
      .then((value) => {
        if (!active) return
        setSettings(value)
        setBlockedDomains(value.blocked_domains.join('\n'))
      })
      .catch((reason: Error) => { if (active) setError(reason.message) })
    return () => { active = false }
  }, [projectId])

  const change = <K extends keyof ProjectNetworkSettings>(key: K, value: ProjectNetworkSettings[K]) => {
    setSettings((current) => current ? { ...current, [key]: value } : current)
  }
  const save = async () => {
    if (!settings || busy) return
    setBusy(true); setError('')
    try {
      const updated = await api<ProjectNetworkSettings>(`/projects/${projectId}/network`, {
        method: 'PUT',
        body: JSON.stringify({
          enabled: settings.enabled,
          search_enabled: settings.search_enabled,
          fetch_enabled: settings.fetch_enabled,
          search_provider: settings.search_provider,
          search_mode: settings.search_mode,
          safe_search: settings.safe_search,
          blocked_domains: blockedDomains.split(/\r?\n|,/).map((item) => item.trim()).filter(Boolean),
          expected_sha256: settings.sha256,
        }),
      })
      setSettings(updated)
      setBlockedDomains(updated.blocked_domains.join('\n'))
    } catch (reason) { setError((reason as Error).message) }
    finally { setBusy(false) }
  }

  if (!settings) return <section className="project-settings-panel">{error ? <p className="tool-error" role="alert">{error}</p> : <p>正在加载联网设置…</p>}</section>
  return <section className="project-settings-panel network-project-settings">
    <div className="network-setting-row">
      <div><strong>项目联网</strong><small>允许新运行注册联网读取工具。</small></div>
      <button type="button" role="switch" className="toggle-switch" aria-label="项目联网" aria-checked={settings.enabled} onClick={() => change('enabled', !settings.enabled)}><span /></button>
    </div>
    <div className="network-settings-card">
      <div className="network-option-grid">
        <label><span>搜索供应商</span><select value={settings.search_provider} onChange={(event) => change('search_provider', event.target.value as 'tavily' | 'brave')}><option value="tavily">Tavily</option><option value="brave">Brave</option></select></label>
        <label><span>搜索模式</span><select value={settings.search_mode} onChange={(event) => change('search_mode', event.target.value as 'balanced' | 'deep')}><option value="balanced">平衡</option><option value="deep">深入</option></select></label>
        <label><span>Safe Search</span><select value={settings.safe_search} onChange={(event) => change('safe_search', event.target.value as 'strict' | 'moderate' | 'off')}><option value="strict">严格</option><option value="moderate">适中</option><option value="off">关闭</option></select></label>
      </div>
      <div className="network-tool-switches">
        <div><span><strong>网页搜索</strong><small>查询 Tavily 或 Brave 的公开网页索引。</small></span><button type="button" role="switch" className="toggle-switch" aria-label="网页搜索" aria-checked={settings.search_enabled} onClick={() => change('search_enabled', !settings.search_enabled)}><span /></button></div>
        <div><span><strong>网页抓取</strong><small>读取通过安全校验的公开网页与 PDF。</small></span><button type="button" role="switch" className="toggle-switch" aria-label="网页抓取" aria-checked={settings.fetch_enabled} onClick={() => change('fetch_enabled', !settings.fetch_enabled)}><span /></button></div>
      </div>
    </div>
    <label className="network-blocked-domains"><span><strong>禁止访问的域名</strong><small>每行一个域名；同时禁止其所有子域名。</small></span><textarea value={blockedDomains} onChange={(event) => setBlockedDomains(event.target.value)} placeholder={'example.com\nnews.example.org'} /></label>
    {!settings.provider_configured || !settings.provider_enabled ? <p className="network-availability">当前搜索供应商{!settings.provider_configured ? '尚未配置 Key' : '未启用'}。<Link to="/settings"><ExternalLink size={13} />前往供应商设置</Link></p> : null}
    <p className="dialog-description">设置变更只影响之后创建的运行；活动运行继续使用启动时的快照。</p>
    {error && <p className="tool-error" role="alert">{error}</p>}
    <div className="dialog-actions"><button type="button" className="primary" disabled={busy} onClick={() => void save()}>{busy ? '正在保存…' : '保存联网设置'}</button></div>
  </section>
}
