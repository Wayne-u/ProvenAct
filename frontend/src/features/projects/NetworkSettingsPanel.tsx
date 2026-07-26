import { Ban, ExternalLink, FileText, Globe2, Search, ShieldCheck } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import { SelectMenu } from '../../shared/SelectMenu'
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
    <header className="network-project-header">
      <span className="network-section-icon"><Globe2 size={18} /></span>
      <div><strong>项目联网</strong><small>允许新运行使用公开网页搜索与安全抓取。</small></div>
      <button type="button" role="switch" className="toggle-switch" aria-label="项目联网" aria-checked={settings.enabled} onClick={() => change('enabled', !settings.enabled)}><span /></button>
    </header>

    <div className="network-settings-grid">
      <section className="network-config-card search-config">
        <header>
          <span className="network-section-icon"><Search size={17} /></span>
          <div><strong>网页搜索</strong><small>从公开索引中查找最新资料。</small></div>
          <button type="button" role="switch" className="toggle-switch compact" aria-label="网页搜索" aria-checked={settings.search_enabled} onClick={() => change('search_enabled', !settings.search_enabled)}><span /></button>
        </header>
        <div className="network-search-fields">
          <label>
            <span>供应商</span>
            <SelectMenu label="搜索供应商" value={settings.search_provider} options={[{ value: 'tavily', label: 'Tavily' }, { value: 'brave', label: 'Brave' }]} onChange={(value) => change('search_provider', value)} />
          </label>
          <label>
            <span>搜索模式</span>
            <SelectMenu label="搜索模式" value={settings.search_mode} options={[{ value: 'balanced', label: '平衡' }, { value: 'deep', label: '深入' }]} onChange={(value) => change('search_mode', value)} />
          </label>
          <label>
            <span>安全搜索</span>
            <SelectMenu label="安全搜索" value={settings.safe_search} options={[{ value: 'strict', label: '严格' }, { value: 'moderate', label: '适中' }, { value: 'off', label: '关闭' }]} onChange={(value) => change('safe_search', value)} />
          </label>
        </div>
        {!settings.provider_configured || !settings.provider_enabled ? <p className="network-availability">当前供应商{!settings.provider_configured ? '尚未配置 Key' : '未启用'}。<Link to="/settings"><ExternalLink size={13} />前往供应商设置</Link></p> : null}
      </section>

      <section className="network-config-card fetch-config">
        <header>
          <span className="network-section-icon"><FileText size={17} /></span>
          <div><strong>网页抓取</strong><small>读取通过安全校验的网页与 PDF。</small></div>
          <button type="button" role="switch" className="toggle-switch compact" aria-label="网页抓取" aria-checked={settings.fetch_enabled} onClick={() => change('fetch_enabled', !settings.fetch_enabled)}><span /></button>
        </header>
        <p>仅允许公开 HTTP/HTTPS 地址；私网、本机与云元数据地址始终拒绝。</p>
      </section>
    </div>

    <label className="network-blocked-domains">
      <span className="network-section-icon"><Ban size={17} /></span>
      <span><strong>禁止访问的域名</strong><small>每行一个域名，配置后同时阻止其所有子域名。</small></span>
      <textarea aria-label="禁止访问的域名" value={blockedDomains} onChange={(event) => setBlockedDomains(event.target.value)} placeholder={'example.com\nnews.example.org'} />
    </label>

    {error && <p className="tool-error" role="alert">{error}</p>}
    <footer className="network-settings-footer">
      <p><ShieldCheck size={15} />设置只影响之后创建的运行，活动运行继续使用启动快照。</p>
      <button type="button" className="primary" disabled={busy} onClick={() => void save()}>{busy ? '正在保存…' : '保存设置'}</button>
    </footer>
  </section>
}
