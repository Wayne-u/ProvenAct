import type {Command} from 'commander'

import {interactiveLogin, interactivePasswordChange} from '../core/auth.js'
import type {CliRuntime} from '../core/runtime.js'

export function registerSystemCommands(program: Command, runtime: () => Promise<CliRuntime>): void {
  program.command('doctor').description('检查 CLI、本地服务与凭据环境').action(async () => {
    const context = await runtime()
    await context.sessions.verify()
    const status = await context.backend.status()
    console.log(`仓库       ${context.paths.repository}`)
    console.log(`Node       ${process.version}`)
    console.log(`Credential 可用`)
    console.log(`服务       ${status.running ? '运行中' : '未运行'}`)
    if (status.health) {
      console.log(`应用       ${status.health.app_version}`)
      console.log(`API 协议   ${status.health.api_protocol_version}`)
      console.log(`模型       ${status.health.chat_model || '未配置'}`)
    }
  })

  const auth = program.command('auth').description('登录与会话管理')
  auth.command('login').description('登录 Local RAG').action(async () => {
    const context = await runtime()
    await context.backend.ensure()
    const user = await interactiveLogin(context.api)
    console.log(`已登录：${user.username}${user.must_change_password ? '（需要修改初始密码）' : ''}`)
  })
  auth.command('status').description('显示当前登录状态').action(async () => {
    const context = await runtime()
    await context.backend.ensure()
    const user = await context.api.me()
    console.log(`${user.username} · ${user.is_admin ? '管理员' : '用户'}`)
  })
  auth.command('logout').description('退出并清除本地会话').action(async () => {
    const context = await runtime()
    await context.api.logout()
    console.log('已退出登录')
  })
  auth.command('password').description('修改当前登录密码').action(async () => {
    const context = await runtime()
    await context.backend.ensure()
    const user = await interactivePasswordChange(context.api)
    console.log(`密码已更新：${user.username}`)
  })

  const server = program.command('server').description('共享后端服务管理')
  server.command('status').description('显示后端状态').action(async () => {
    const context = await runtime()
    const status = await context.backend.status()
    console.log(status.running
      ? `运行中 · ${status.health?.app_version ?? '未知版本'}${status.owned ? ' · CLI 启动' : ''}`
      : '未运行')
  })
  server.command('start').description('启动共享后端').action(async () => {
    const context = await runtime()
    const health = await context.backend.start()
    console.log(`已启动 · ${health.app_version} · ${context.api.baseUrl}`)
  })
  server.command('stop').description('停止由 CLI 启动的后端').action(async () => {
    const context = await runtime()
    console.log(await context.backend.stop() ? '已停止' : '没有由 CLI 启动的后端')
  })
  server.command('logs').description('显示后端日志路径').action(async () => {
    const context = await runtime()
    console.log(context.paths.logDirectory)
  })
}
