import {ApiError, type ApiClient} from './api.js'
import {promptSecret, promptText} from './prompt.js'
import type {AuthUser} from './schemas.js'

export async function interactiveLogin(api: ApiClient): Promise<AuthUser> {
  if (!process.stdin.isTTY) {
    throw new ApiError('未登录，请先执行 provenact auth login', 401, 'not_authenticated')
  }
  const username = await promptText('用户名：')
  const password = await promptSecret('密码：')
  return api.login(username, password)
}

export async function interactivePasswordChange(api: ApiClient): Promise<AuthUser> {
  const currentPassword = await promptSecret('当前密码：')
  const newPassword = await promptSecret('新密码（至少 12 位）：')
  const confirmation = await promptSecret('确认新密码：')
  if (newPassword !== confirmation) throw new Error('两次输入的新密码不一致')
  return api.changePassword(currentPassword, newPassword)
}

export async function ensureAuthenticated(api: ApiClient): Promise<AuthUser> {
  let user: AuthUser
  try {
    user = await api.me()
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error
    user = await interactiveLogin(api)
  }
  return user.must_change_password ? interactivePasswordChange(api) : user
}
