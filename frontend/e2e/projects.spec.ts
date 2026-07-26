import { existsSync } from 'node:fs'
import { expect, test, csrfToken } from './auth'
import {
  createProjectFixture,
  disposeProject,
  selectProjectFolder,
} from './project-fixture'

test('archives, restores, and permanently deletes a local project without deleting its folder', async ({ page }) => {
  test.setTimeout(90_000)
  const fixture = createProjectFixture()
  try {
    await page.goto('/knowledge-bases')
    await selectProjectFolder(page, fixture.rootPath)
    await expect(page).toHaveURL(/\/projects\/[^/]+\/chat$/)

    const projectId = new URL(page.url()).pathname.match(/^\/projects\/([^/]+)\/chat$/)?.[1]
    if (!projectId) throw new Error(`无法从项目 URL 读取 ID：${page.url()}`)
    fixture.projectId = projectId
    const activeProjects = await (await page.request.get('/api/projects')).json()
    const project = activeProjects.find((item: { id: string }) => item.id === projectId)
    if (!project) throw new Error(`未找到 E2E 项目：${fixture.rootPath}`)
    expect(project.root_path).toBe(fixture.rootPath)
    expect(existsSync(fixture.rootPath)).toBe(true)
    const conversationTitle = `归档恢复对话 ${Date.now()}`
    const conversationResponse = await page.request.post(`/api/projects/${project.id}/conversations`, {
      headers: { 'X-CSRF-Token': csrfToken! },
      data: { title: conversationTitle },
    })
    expect(conversationResponse.status()).toBe(201)
    const conversation = await conversationResponse.json()
    const deletedConversationTitle = `永久删除对话 ${Date.now()}`
    const deletedConversationResponse = await page.request.post(
      `/api/projects/${project.id}/conversations`,
      {
        headers: { 'X-CSRF-Token': csrfToken! },
        data: { title: deletedConversationTitle },
      },
    )
    expect(deletedConversationResponse.status()).toBe(201)
    const deletedConversation = await deletedConversationResponse.json()

    await page.reload()
    const conversationRow = page.locator('.conversation-row').filter({ hasText: conversationTitle })
    await conversationRow.hover()
    await conversationRow.getByRole('button', { name: `归档 ${conversationTitle}` }).click()
    await page.getByRole('dialog', { name: '归档会话' })
      .getByRole('button', { name: '确认归档' }).click()
    await expect(conversationRow).toHaveCount(0)
    await expect(page).toHaveURL('/projects/archived')
    const archivedConversation = page.getByRole('article').filter({ hasText: conversationTitle })
    await expect(archivedConversation).toContainText(project.name)
    expect((await archivedConversation.boundingBox())?.height).toBeLessThanOrEqual(80)
    await archivedConversation.getByRole('button', { name: '恢复' }).click()
    await expect(archivedConversation).toHaveCount(0)
    await expect(page.getByRole('link', { name: conversationTitle })).toBeVisible()

    const deletedConversationRow = page.locator('.conversation-row').filter({ hasText: deletedConversationTitle })
    await deletedConversationRow.hover()
    await deletedConversationRow.getByRole('button', { name: `归档 ${deletedConversationTitle}` }).click()
    await page.getByRole('dialog', { name: '归档会话' })
      .getByRole('button', { name: '确认归档' }).click()
    await expect(page).toHaveURL('/projects/archived')
    const deletedConversationCard = page.getByRole('article').filter({ hasText: deletedConversationTitle })
    await deletedConversationCard.getByRole('button', { name: '永久删除' }).click()
    const deleteConversationDialog = page.getByRole('dialog', { name: '永久删除会话' })
    const deleteConversationRequest = page.waitForResponse((response) => (
      response.url().endsWith(`/api/conversations/${deletedConversation.id}`)
      && response.request().method() === 'DELETE'
    ))
    await deleteConversationDialog.getByRole('button', { name: '确认永久删除' }).click()
    expect((await deleteConversationRequest).status()).toBe(204)
    await expect(deletedConversationCard).toHaveCount(0)

    const sidebarProject = page.locator('.project-item').filter({ hasText: project.name }).first()
    await sidebarProject.hover()
    await page.getByRole('button', { name: `${project.name} 项目操作` }).click()
    const projectMenuBox = await page.locator('.project-row-menu').boundingBox()
    expect(projectMenuBox?.y).toBeGreaterThanOrEqual(0)
    expect((projectMenuBox?.y || 0) + (projectMenuBox?.height || 0)).toBeLessThanOrEqual(
      page.viewportSize()?.height || 0,
    )
    await page.getByRole('button', { name: '归档项目' }).click()
    await page.getByRole('dialog', { name: '归档项目' })
      .getByRole('button', { name: '确认归档' }).click()
    await expect(page).toHaveURL('/projects/archived')
    expect(existsSync(fixture.rootPath)).toBe(true)

    let archivedCard = page.locator('.archived-project-card').filter({ hasText: project.name })
    await expect(archivedCard).toContainText(fixture.rootPath)
    expect((await archivedCard.boundingBox())?.height).toBeLessThanOrEqual(80)
    await archivedCard.getByRole('button', { name: '恢复' }).click()
    await expect(archivedCard).toHaveCount(0)
    expect(existsSync(fixture.rootPath)).toBe(true)
    await expect(page.getByRole('link', { name: conversationTitle })).toHaveAttribute(
      'href',
      `/projects/${project.id}/chat/${conversation.id}`,
    )

    await sidebarProject.hover()
    await page.getByRole('button', { name: `${project.name} 项目操作` }).click()
    await page.getByRole('button', { name: '归档项目' }).click()
    await page.getByRole('dialog', { name: '归档项目' })
      .getByRole('button', { name: '确认归档' }).click()
    await expect(page).toHaveURL('/projects/archived')
    expect(existsSync(fixture.rootPath)).toBe(true)

    archivedCard = page.locator('.archived-project-card').filter({ hasText: project.name })
    await archivedCard.getByRole('button', { name: '永久删除' }).click()
    const deleteDialog = page.getByRole('dialog', { name: '永久删除项目' })
    await expect(deleteDialog).toContainText(fixture.rootPath)
    const deleteResponse = page.waitForResponse((response) => (
      response.url().endsWith(`/api/projects/${project.id}`)
      && response.request().method() === 'DELETE'
    ))
    await deleteDialog.getByRole('button', { name: '确认永久删除' }).click()
    const completedDeleteResponse = await deleteResponse
    if (completedDeleteResponse.ok()) fixture.projectId = undefined
    expect(completedDeleteResponse.status()).toBe(204)

    await expect(archivedCard).toHaveCount(0)
    expect(existsSync(fixture.rootPath)).toBe(true)
    expect((await page.request.get(`/api/projects/${project.id}/directories`)).status()).toBe(404)

    const remainingActive = await (await page.request.get('/api/projects')).json()
    const remainingArchived = await (await page.request.get('/api/projects?archived=true')).json()
    expect(remainingActive.some((item: { id: string }) => item.id === project.id)).toBe(false)
    expect(remainingArchived.some((item: { id: string }) => item.id === project.id)).toBe(false)
  } finally {
    await disposeProject(page.request, csrfToken!, fixture)
  }
})
