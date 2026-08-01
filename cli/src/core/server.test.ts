import {mkdtemp, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {afterEach, describe, expect, it} from 'vitest'

import type {ApiClient} from './api.js'
import type {RuntimePaths} from './paths.js'
import {BackendManager} from './server.js'

const directories: string[] = []

afterEach(async () => {
  await Promise.all(directories.splice(0).map((path) => rm(path, {recursive: true, force: true})))
})

describe('BackendManager ownership', () => {
  it('does not claim a PID recorded for a different server URL', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'provenact-server-'))
    directories.push(directory)
    const serverRecord = join(directory, 'server.json')
    await writeFile(serverRecord, JSON.stringify({
      pid: process.pid,
      startedAt: new Date().toISOString(),
      serverUrl: 'http://127.0.0.1:8000/api',
    }))
    const api = {
      baseUrl: 'http://127.0.0.1:8010/api',
      health: async () => ({api_protocol_version: 1}),
    } as unknown as ApiClient
    const paths = {serverRecord} as RuntimePaths

    const status = await new BackendManager(api, paths).status()

    expect(status.running).toBe(true)
    expect(status.owned).toBe(false)
  })
})
