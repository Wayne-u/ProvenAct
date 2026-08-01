import {existsSync, readFileSync} from 'node:fs'
import {dirname, join, resolve} from 'node:path'
import {fileURLToPath} from 'node:url'

export interface RuntimePaths {
  repository: string
  python: string
  backend: string
  bridge: string
  backendLauncher: string
  logDirectory: string
  serverRecord: string
  configDirectory: string
}

function isRepository(path: string): boolean {
  return existsSync(join(path, 'backend', 'pyproject.toml'))
    && existsSync(join(path, 'scripts', 'start.ps1'))
}

function findRepository(start: string): string | undefined {
  let current = resolve(start)
  while (true) {
    if (isRepository(current)) return current
    const parent = dirname(current)
    if (parent === current) return undefined
    current = parent
  }
}

export function resolveRuntimePaths(
  environment: NodeJS.ProcessEnv = process.env,
  moduleUrl = import.meta.url,
): RuntimePaths {
  const explicit = environment.PROVENACT_REPO_ROOT
  const repository = explicit
    ? (isRepository(explicit) ? resolve(explicit) : undefined)
    : findRepository(dirname(fileURLToPath(moduleUrl))) ?? findRepository(process.cwd())
  if (!repository) throw new Error('无法定位 ProvenAct 仓库，请设置 PROVENACT_REPO_ROOT')
  const configRoot = environment.APPDATA
  if (!configRoot) throw new Error('APPDATA 未设置，无法保存 CLI 配置')
  return {
    repository,
    python: join(repository, '.venv', 'Scripts', 'python.exe'),
    backend: join(repository, 'backend'),
    bridge: join(repository, 'cli', 'bridge', 'keyring_bridge.py'),
    backendLauncher: join(repository, 'cli', 'bridge', 'start_backend.ps1'),
    logDirectory: join(repository, 'logs'),
    serverRecord: join(repository, 'logs', 'cli-backend.json'),
    configDirectory: join(configRoot, 'provenact'),
  }
}

export function repositoryOriginToken(repository: string): string {
  const envFile = join(repository, '.env')
  if (!existsSync(envFile)) return ''
  for (const rawLine of readFileSync(envFile, 'utf8').split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const match = /^ORIGIN_TOKEN\s*=\s*(.*)$/.exec(line)
    if (!match) continue
    const value = match[1]?.trim() ?? ''
    return value.replace(/^(['"])(.*)\1$/, '$2')
  }
  return ''
}
