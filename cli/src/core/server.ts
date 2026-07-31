import {spawnSync} from 'node:child_process'
import {existsSync, mkdirSync, readFileSync, rmSync} from 'node:fs'
import {readFile, rm, writeFile} from 'node:fs/promises'
import {join} from 'node:path'
import {z} from 'zod'

import {ApiClient, ApiNetworkError} from './api.js'
import type {RuntimePaths} from './paths.js'
import type {Health} from './schemas.js'

const API_PROTOCOL_VERSION = 1

const serverRecordSchema = z.object({
  pid: z.number().int().positive(),
  startedAt: z.string(),
  serverUrl: z.url(),
})

export class ProtocolError extends Error {}

export interface ServerStatus {
  running: boolean
  owned: boolean
  health?: Health
}

function compatible(health: Health): Health {
  if (health.api_protocol_version !== API_PROTOCOL_VERSION) {
    throw new ProtocolError(
      `API 协议不兼容：CLI=${API_PROTOCOL_VERSION}，服务=${health.api_protocol_version}`,
    )
  }
  return health
}

function processExists(pid: number): boolean {
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

export class BackendManager {
  constructor(
    private readonly api: ApiClient,
    private readonly paths: RuntimePaths,
  ) {}

  private async ownedPid(): Promise<number | undefined> {
    try {
      const record = serverRecordSchema.parse(JSON.parse(await readFile(this.paths.serverRecord, 'utf8')))
      if (record.serverUrl !== this.api.baseUrl) return undefined
      if (processExists(record.pid)) return record.pid
      await rm(this.paths.serverRecord, {force: true})
      return undefined
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
      if (error instanceof SyntaxError || error instanceof z.ZodError) {
        throw new Error(`CLI 后端进程记录无效：${this.paths.serverRecord}`, {cause: error})
      }
      throw error
    }
  }

  async status(): Promise<ServerStatus> {
    const owned = Boolean(await this.ownedPid())
    try {
      return {running: true, owned, health: compatible(await this.api.health())}
    } catch (error) {
      if (error instanceof ApiNetworkError) return {running: false, owned}
      throw error
    }
  }

  async ensure(): Promise<Health> {
    const status = await this.status()
    if (status.health) return status.health
    if (this.api.baseUrl !== 'http://127.0.0.1:8000/api') {
      throw new ApiNetworkError(`远程服务不可用：${this.api.baseUrl}`)
    }
    return this.start()
  }

  async start(): Promise<Health> {
    const current = await this.status()
    if (current.health) return current.health
    if (!existsSync(this.paths.python)) {
      throw new Error(`Python 环境不存在：${this.paths.python}，请先运行 scripts/setup.ps1`)
    }
    mkdirSync(this.paths.logDirectory, {recursive: true})
    const launchPidFile = join(this.paths.logDirectory, `cli-backend-launch-${process.pid}.txt`)
    const launched = spawnSync('powershell.exe', [
      '-NoProfile',
      '-NonInteractive',
      '-ExecutionPolicy', 'Bypass',
      '-File', this.paths.backendLauncher,
      '-Python', this.paths.python,
      '-Backend', this.paths.backend,
      '-Stdout', join(this.paths.logDirectory, 'cli-backend.log'),
      '-Stderr', join(this.paths.logDirectory, 'cli-backend.error.log'),
      '-PidFile', launchPidFile,
    ], {stdio: 'ignore', windowsHide: true})
    if (launched.status !== 0) {
      throw new Error(`后端进程启动失败：${launched.error?.message ?? `退出码 ${launched.status ?? -1}`}`)
    }
    let pid: number
    try {
      pid = Number.parseInt(readFileSync(launchPidFile, 'utf8').trim(), 10)
    } finally {
      rmSync(launchPidFile, {force: true})
    }
    if (!Number.isInteger(pid) || pid <= 0) throw new Error('后端进程未返回有效 PID')
    await writeFile(
      this.paths.serverRecord,
      `${JSON.stringify({pid, startedAt: new Date().toISOString(), serverUrl: this.api.baseUrl}, null, 2)}\n`,
      'utf8',
    )
    const deadline = Date.now() + 30_000
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 250))
      if (!processExists(pid)) break
      try {
        return compatible(await this.api.health())
      } catch (error) {
        if (!(error instanceof ApiNetworkError)) throw error
      }
    }
    throw new Error(`后端启动失败，请检查 ${join(this.paths.logDirectory, 'cli-backend.error.log')}`)
  }

  async stop(): Promise<boolean> {
    const pid = await this.ownedPid()
    if (!pid) return false
    const status = await this.status()
    if (!status.health) throw new Error('CLI 记录的后端进程存在，但健康检查失败；拒绝停止未确认的进程')
    process.kill(pid)
    await rm(this.paths.serverRecord, {force: true})
    return true
  }
}
