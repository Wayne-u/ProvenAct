import {mkdtemp, mkdir, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {afterEach, describe, expect, it} from 'vitest'

import type {Project} from '../core/schemas.js'
import {droppedFilePaths, projectResources} from './resources.js'

const timestamp = '2026-08-01T00:00:00Z'
const temporaryDirectories: string[] = []

afterEach(async () => {
  await Promise.all(temporaryDirectories.splice(0).map((path) => rm(path, {recursive: true, force: true})))
})

describe('CLI resources', () => {
  it('indexes project files, directories, and mounted knowledge bases', async () => {
    const root = await mkdtemp(join(tmpdir(), 'provenact-resources-'))
    temporaryDirectories.push(root)
    await mkdir(join(root, 'src'))
    await writeFile(join(root, 'src', 'app.ts'), 'export {}')
    await writeFile(join(root, '.env'), 'API_KEY=secret')
    await writeFile(join(root, '.env.example'), 'API_KEY=')
    await mkdir(join(root, 'dist'))
    await writeFile(join(root, 'dist', 'bundle.js'), 'compiled')
    const project: Project = {
      id: 'project-1', name: '项目', root_path: root, archived_at: null,
      created_at: timestamp, updated_at: timestamp,
      knowledge_bases: [{id: 'kb-1', name: '产品文档'}],
    }

    const resources = await projectResources(project)

    expect(resources).toEqual(expect.arrayContaining([
      expect.objectContaining({kind: 'reference', label: '产品文档', detail: '知识库'}),
      expect.objectContaining({kind: 'reference', label: 'src', detail: '项目目录'}),
      expect.objectContaining({kind: 'file', label: 'src/app.ts'}),
      expect.objectContaining({kind: 'file', label: '.env.example'}),
    ]))
    expect(resources.some((item) => item.label === '.env' || item.label.startsWith('dist'))).toBe(false)
  })

  it('recognizes quoted absolute file paths from terminal drop paste', async () => {
    const root = await mkdtemp(join(tmpdir(), 'provenact-drop-'))
    temporaryDirectories.push(root)
    const first = join(root, 'first file.txt')
    const second = join(root, 'second.txt')
    await Promise.all([writeFile(first, 'first'), writeFile(second, 'second')])

    expect(await droppedFilePaths(`"${first}" "${second}"`)).toEqual([first, second])
    expect(await droppedFilePaths('ordinary pasted text')).toEqual([])
  })
})
