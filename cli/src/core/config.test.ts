import {mkdtemp, readFile, rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'

import {afterEach, describe, expect, it} from 'vitest'

import {ConfigStore} from './config.js'

const directories: string[] = []

afterEach(async () => {
  await Promise.all(directories.splice(0).map((path) => rm(path, {recursive: true, force: true})))
})

describe('ConfigStore', () => {
  it('returns defaults and persists non-secret state atomically', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'provenact-cli-'))
    directories.push(directory)
    const store = new ConfigStore(directory)
    const defaults = await store.read()

    expect(defaults.serverUrl).toBe('http://127.0.0.1:8000/api')
    await store.write({...defaults, projectId: 'project-1', theme: 'dark'})

    expect(await store.read()).toMatchObject({projectId: 'project-1', theme: 'dark'})
    expect(await readFile(store.path, 'utf8')).not.toContain('password')
  })
})
