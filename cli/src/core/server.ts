import {spawn} from 'node:child_process'
import {closeSync, existsSync, mkdirSync, openSync} from 'node:fs'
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
    const stdout = openSync(join(this.paths.logDirectory, 'cli-backend.log'), 'a')
    const stderr = openSync(join(this.paths.logDirectory, 'cli-backend.error.log'), 'a')
    let child
    try {
      child = spawn(
        this.paths.python,
        ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'],
        {
          cwd: this.paths.backend,
          detached: true,
          windowsHide: true,
          stdio: ['ignore', stdout, stderr],
        },
      )
    } finally {
      closeSync(stdout)
      closeSync(stderr)
    }
    if (!child.pid) throw new Error('后端进程未返回 PID')
    child.unref()
    await writeFile(
      this.paths.serverRecord,
      `${JSON.stringify({pid: child.pid, startedAt: new Date().toISOString(), serverUrl: this.api.baseUrl}, null, 2)}\n`,
      'utf8',
    )
    const deadline = Date.now() + 30_000
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 250))
      if (!processExists(child.pid)) break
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
