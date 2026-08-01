import {createHash} from 'node:crypto'
import {spawn} from 'node:child_process'
import {access} from 'node:fs/promises'

import {sessionCookiesSchema, type SessionCookies} from './schemas.js'

const SERVICE = 'local-rag-cli'

interface CommandResult {
  code: number
  stdout: string
}

function runBridge(
  python: string,
  bridge: string,
  action: 'get' | 'set' | 'delete',
  account: string,
  input = '',
): Promise<CommandResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(python, [bridge, action, SERVICE, account], {
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    let stdout = ''
    let stderr = ''
    child.stdout.setEncoding('utf8').on('data', (chunk: string) => { stdout += chunk })
    child.stderr.setEncoding('utf8').on('data', (chunk: string) => { stderr += chunk })
    child.once('error', reject)
    child.once('close', (code) => {
      if (code === 0) resolve({code: 0, stdout})
      else reject(new Error(`Windows Credential Manager 操作失败（退出码 ${code ?? -1}）：${stderr.trim()}`))
    })
    child.stdin.end(input)
  })
}

export interface SessionStore {
  read(): Promise<SessionCookies | undefined>
  write(value: SessionCookies): Promise<void>
  clear(): Promise<void>
}

export class KeyringSessionStore implements SessionStore {
  private readonly account: string

  constructor(
    private readonly python: string,
    private readonly bridge: string,
    serverUrl: string,
  ) {
    this.account = createHash('sha256').update(serverUrl).digest('hex')
  }

  async verify(): Promise<void> {
    await Promise.all([access(this.python), access(this.bridge)])
  }

  async read(): Promise<SessionCookies | undefined> {
    await this.verify()
    const result = await runBridge(this.python, this.bridge, 'get', this.account)
    if (!result.stdout) return undefined
    try {
      return sessionCookiesSchema.parse(JSON.parse(result.stdout))
    } catch (error) {
      throw new Error('Credential Manager 中的 CLI 会话已损坏，请执行 provenact auth logout', {cause: error})
    }
  }

  async write(value: SessionCookies): Promise<void> {
    await this.verify()
    await runBridge(
      this.python,
      this.bridge,
      'set',
      this.account,
      JSON.stringify(sessionCookiesSchema.parse(value)),
    )
  }

  async clear(): Promise<void> {
    await this.verify()
    await runBridge(this.python, this.bridge, 'delete', this.account)
  }
}
