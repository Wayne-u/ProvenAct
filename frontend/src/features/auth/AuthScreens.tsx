import { CircleAlert, LoaderCircle, LockKeyhole } from 'lucide-react'
import { type FormEvent, useState } from 'react'

import { api } from '../../shared/api'

export interface AuthUser {
  username: string
  is_admin: boolean
  must_change_password: boolean
}

function AuthError({ message }: { message: string }) {
  return <div className="error-note"><CircleAlert size={16} />{message}</div>
}

export function LoginPage({ onLogin }: { onLogin: (user: AuthUser) => void }) {
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setBusy(true); setError('')
    try {
      onLogin(await api<AuthUser>('/auth/login', {
        method: 'POST', body: JSON.stringify({ username, password }),
      }))
    } catch (value) { setError((value as Error).message) } finally { setBusy(false) }
  }
  return <main className="auth-page"><section className="auth-card"><span className="auth-icon"><LockKeyhole size={25} /></span><span className="eyebrow">SECURE ACCESS</span><h1>登录 Local RAG</h1><p>首次启动的管理员密码保存在本机 <code>data/initial-admin.txt</code>，登录后必须立即修改。</p><form className="form-stack" onSubmit={submit}><label>用户名<input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required /></label><label>密码<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>{error && <AuthError message={error} />}<button className="primary wide" disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : <LockKeyhole size={16} />}登录</button></form></section></main>
}

export function ChangePasswordPage({ user, onChanged }: { user: AuthUser; onChanged: (user: AuthUser) => void }) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    if (newPassword !== confirm) { setError('两次输入的新密码不一致'); return }
    setBusy(true)
    setError('')
    try {
      onChanged(await api<AuthUser>('/auth/change-password', {
        method: 'POST', body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      }))
    } catch (value) { setError((value as Error).message) } finally { setBusy(false) }
  }
  return <main className="auth-page"><section className="auth-card"><span className="auth-icon"><LockKeyhole size={25} /></span><span className="eyebrow">PASSWORD UPDATE</span><h1>修改初始密码</h1><p>账户 <strong>{user.username}</strong> 首次登录必须设置至少 12 位的新密码。</p><form className="form-stack" onSubmit={submit}><label>当前密码<input type="password" autoComplete="current-password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} required /></label><label>新密码<input type="password" minLength={12} autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} required /></label><label>确认新密码<input type="password" minLength={12} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required /></label>{error && <AuthError message={error} />}<button className="primary wide" disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : null}{busy ? '正在保存…' : '保存新密码'}</button></form></section></main>
}
