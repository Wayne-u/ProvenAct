import {mkdtemp, rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {afterEach, describe, expect, it, vi} from 'vitest'

import {createRuntime} from './runtime.js'

const directories: string[] = []

afterEach(async () => {
  vi.unstubAllEnvs()
  await Promise.all(directories.splice(0).map((path) => rm(path, {recursive: true, force: true})))
})

describe('CLI runtime configuration', () => {
  it('uses a temporary server URL without writing it into stored configuration', async () => {
    const appData = await mkdtemp(join(tmpdir(), 'provenact-runtime-'))
    directories.push(appData)
    vi.stubEnv('APPDATA', appData)
    vi.stubEnv('PROVENACT_REPO_ROOT', process.cwd().replace(/[\\/]cli$/, ''))
    vi.stubEnv('PROVENACT_SERVER_URL', 'http://127.0.0.1:8010/api')

    const runtime = await createRuntime()

    expect(runtime.api.baseUrl).toBe('http://127.0.0.1:8010/api')
    expect(runtime.config.serverUrl).toBe('http://127.0.0.1:8000/api')
  })
})
