import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { basename, dirname, parse, relative, resolve, sep } from 'node:path'
import { tmpdir } from 'node:os'
import type { APIRequestContext, Page } from '@playwright/test'

const workspacePrefix = 'local-agent-e2e-'

export interface ProjectFixture {
  rootPath: string
  projectId?: string
}

export function createProjectFixture(): ProjectFixture {
  const rootPath = mkdtempSync(resolve(tmpdir(), workspacePrefix))
  mkdirSync(resolve(rootPath, 'src'))
  mkdirSync(resolve(rootPath, 'docs'))
  return { rootPath }
}

export async function createProject(
  request: APIRequestContext,
  csrfToken: string,
  fixture: ProjectFixture,
  name = `E2E 项目 ${Date.now()}`,
) {
  const response = await request.post('/api/projects', {
    headers: { 'X-CSRF-Token': csrfToken },
    data: { root_path: fixture.rootPath, name },
  })
  if (!response.ok()) throw new Error(`创建项目失败：${response.status()} ${await response.text()}`)
  const project = await response.json()
  fixture.projectId = project.id
  return project
}

export async function selectProjectFolder(page: Page, rootPath: string) {
  const driveRoot = parse(rootPath).root
  await page.getByRole('button', { name: '添加项目' }).click()
  const dialog = page.getByRole('dialog', { name: '选择项目文件夹' })
  await dialog.getByRole('button', { name: driveRoot, exact: true }).click()
  const segments = relative(driveRoot, rootPath).split(sep).filter(Boolean)
  for (const segment of segments) {
    await dialog.getByRole('button', { name: segment, exact: true }).click()
  }
  await dialog.getByRole('button', { name: '使用当前目录' }).click()
}

export async function disposeProject(
  request: APIRequestContext,
  csrfToken: string,
  fixture: ProjectFixture,
) {
  if (fixture.projectId) {
    const headers = { 'X-CSRF-Token': csrfToken }
    const archived = await request.post(`/api/projects/${fixture.projectId}/archive`, { headers })
    if (!archived.ok()) throw new Error(`归档 E2E 项目失败：${archived.status()} ${await archived.text()}`)
    const deleted = await request.delete(`/api/projects/${fixture.projectId}`, { headers })
    if (!deleted.ok()) throw new Error(`删除 E2E 项目失败：${deleted.status()} ${await deleted.text()}`)
  }
  const canonicalTemp = resolve(tmpdir())
  const canonicalRoot = resolve(fixture.rootPath)
  if (dirname(canonicalRoot) !== canonicalTemp || !basename(canonicalRoot).startsWith(workspacePrefix)) {
    throw new Error(`拒绝清理非 E2E 临时目录：${canonicalRoot}`)
  }
  rmSync(canonicalRoot, { recursive: true, force: true })
}
