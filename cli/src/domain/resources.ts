import {readdir, stat} from 'node:fs/promises'
import {isAbsolute, join, relative} from 'node:path'

import type {Project} from '../core/schemas.js'
import type {RunReference} from './chat.js'

export type ResourceItem =
  | {id: string; kind: 'file'; label: string; detail: '项目文件'; path: string}
  | {id: string; kind: 'reference'; label: string; detail: '项目目录' | '知识库'; reference: RunReference}

const ignoredDirectories = new Set([
  '.aws', '.azure', '.git', '.gnupg', '.hg', '.idea', '.kube', '.mypy_cache',
  '.pytest_cache', '.ruff_cache', '.ssh', '.svn', '.venv', '.vscode', '__pycache__',
  'build', 'dist', 'node_modules', 'target', 'venv',
])
const sensitiveNames = new Set([
  '.env', '.envrc', '.netrc', '.npmrc', '.pypirc', 'credentials', 'credentials.json',
  'id_ed25519', 'id_rsa', 'secrets.json',
])
const publicEnvironmentTemplates = new Set(['.env.example', '.env.sample', '.env.template'])

function isSensitive(name: string): boolean {
  const normalized = name.toLocaleLowerCase()
  return sensitiveNames.has(normalized)
    || (normalized.startsWith('.env.') && !publicEnvironmentTemplates.has(normalized))
    || normalized.includes('credential')
    || normalized.endsWith('.secret')
    || normalized.endsWith('.token')
    || ['.pem', '.key', '.p12', '.pfx', '.keystore'].some((suffix) => normalized.endsWith(suffix))
}

export async function projectResources(
  project: Pick<Project, 'root_path' | 'knowledge_bases'>,
  limit = 2_000,
): Promise<ResourceItem[]> {
  const resources: ResourceItem[] = project.knowledge_bases.map((item) => ({
    id: `kb:${item.id}`,
    kind: 'reference',
    label: item.name,
    detail: '知识库',
    reference: {kind: 'knowledge_base', knowledge_base_id: item.id},
  }))
  const pending = [project.root_path]
  while (pending.length && resources.length < limit) {
    const directory = pending.shift()
    if (!directory) break
    let entries
    try {
      entries = await readdir(directory, {withFileTypes: true})
    } catch {
      continue
    }
    for (const entry of entries) {
      if (resources.length >= limit) break
      if (entry.isSymbolicLink() || isSensitive(entry.name)) continue
      const path = join(directory, entry.name)
      const label = relative(project.root_path, path).replaceAll('\\', '/')
      if (entry.isDirectory()) {
        if (ignoredDirectories.has(entry.name.toLocaleLowerCase())) continue
        pending.push(path)
        resources.push({
          id: `dir:${label}`, kind: 'reference', label, detail: '项目目录',
          reference: {kind: 'workspace_path', path: label},
        })
      } else if (entry.isFile()) {
        resources.push({id: `file:${label}`, kind: 'file', label, detail: '项目文件', path})
      }
    }
  }
  const groupOrder = {'知识库': 0, '项目目录': 1, '项目文件': 2} as const
  return resources.sort((left, right) => (
    groupOrder[left.detail] - groupOrder[right.detail] || left.label.localeCompare(right.label)
  ))
}

function unquote(value: string): string {
  return /^(["']).*\1$/u.test(value) ? value.slice(1, -1) : value
}

async function allFiles(paths: string[]): Promise<boolean> {
  if (!paths.length || paths.some((path) => !isAbsolute(path))) return false
  const results = await Promise.all(paths.map(async (path) => {
    try {
      return (await stat(path)).isFile()
    } catch {
      return false
    }
  }))
  return results.every(Boolean)
}

export async function droppedFilePaths(text: string): Promise<string[]> {
  const value = text.trim()
  if (!value) return []
  const whole = unquote(value)
  if (await allFiles([whole])) return [whole]
  const paths = (value.match(/"[^"]+"|'[^']+'|\S+/gu) ?? []).map(unquote)
  return await allFiles(paths) ? paths : []
}
