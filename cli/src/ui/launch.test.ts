import {describe, expect, it} from 'vitest'

import type {NavigationSnapshot} from '../domain/navigation.js'
import {projectForWorkingDirectory} from './launch.js'

const timestamp = '2026-08-01T00:00:00Z'
const projects: NavigationSnapshot['projects'] = [
  {id: 'outer', name: '工作区', root_path: 'D:\\work', archived_at: null, created_at: timestamp, updated_at: timestamp, knowledge_bases: []},
  {id: 'inner', name: '应用', root_path: 'D:\\work\\app', archived_at: null, created_at: timestamp, updated_at: timestamp, knowledge_bases: []},
]

describe('interactive launch selection', () => {
  it('opens only the project rooted at the exact working directory', () => {
    expect(projectForWorkingDirectory(projects, 'D:\\work\\app')?.id).toBe('inner')
    expect(projectForWorkingDirectory(projects, 'D:\\work\\app\\src')).toBeUndefined()
    expect(projectForWorkingDirectory(projects, 'D:\\other')).toBeUndefined()
  })
})
