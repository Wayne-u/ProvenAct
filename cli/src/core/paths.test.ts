import {mkdir, mkdtemp, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'

import {afterEach, describe, expect, it} from 'vitest'

import {resolveRuntimePaths} from './paths.js'

const directories: string[] = []

afterEach(async () => {
  await Promise.all(directories.splice(0).map((path) => rm(path, {recursive: true, force: true})))
})

describe('resolveRuntimePaths', () => {
  it('finds the repository from a linked CLI module', async () => {
    const repository = await mkdtemp(join(tmpdir(), 'provenact-repo-'))
    directories.push(repository)
    await Promise.all([
      mkdir(join(repository, 'backend'), {recursive: true}),
      mkdir(join(repository, 'scripts'), {recursive: true}),
      mkdir(join(repository, 'cli', 'dist'), {recursive: true}),
    ])
    await Promise.all([
      writeFile(join(repository, 'backend', 'pyproject.toml'), ''),
      writeFile(join(repository, 'scripts', 'start.ps1'), ''),
    ])

    const paths = resolveRuntimePaths(
      {APPDATA: join(repository, 'appdata')},
      pathToFileURL(join(repository, 'cli', 'dist', 'index.js')).href,
    )

    expect(paths.repository).toBe(repository)
    expect(paths.configDirectory).toBe(join(repository, 'appdata', 'provenact'))
  })
})
