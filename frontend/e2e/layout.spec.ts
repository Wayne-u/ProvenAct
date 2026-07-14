import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test } from './auth'

const screenshotDir = process.env.E2E_SCREENSHOT_DIR

async function assertNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(overflow).toBeLessThanOrEqual(1)
}

async function saveScreenshot(page: Page, name: string) {
  if (!screenshotDir) return
  mkdirSync(screenshotDir, { recursive: true })
  await page.screenshot({ path: join(screenshotDir, name), fullPage: true })
}

test('verifies the responsive knowledge base shell', async ({ page }) => {
  test.setTimeout(90_000)
  const response = await page.request.get('/api/knowledge-bases')
  const [knowledgeBase] = await response.json()
  expect(knowledgeBase).toBeTruthy()

  const conversationResponse = await page.request.get(`/api/conversations?knowledge_base_id=${knowledgeBase.id}`)
  const [conversation] = await conversationResponse.json()
  const chatPath = `/kb/${knowledgeBase.id}/chat${conversation ? `/${conversation.id}` : ''}`

  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.goto(chatPath)
  await page.evaluate(() => localStorage.setItem('layout.sidebarCollapsed', 'false'))
  await page.reload()
  await expect(page.locator('.sidebar')).toHaveCount(1)
  await expect(page.locator('.session-panel')).toHaveCount(0)
  await expect(page.locator('.sidebar')).toHaveCSS('width', '272px')
  await expect(page.locator('.chat-main')).toBeVisible()
  const activeProject = page.locator('.project-item').filter({ has: page.getByRole('link', { name: knowledgeBase.name, exact: true }) })
  await expect(activeProject).not.toHaveClass(/active/)
  if (conversation) {
    await expect(activeProject.locator('.start-chat-link')).not.toHaveClass(/active/)
    await expect(activeProject.locator('.conversation-row').filter({ hasText: conversation.title })).toHaveClass(/active/)
  }
  await expect(page.getByText('后端已连接')).toBeVisible()
  await expect(page.getByText(/Ollama 已连接/)).toHaveCount(0)
  await assertNoHorizontalOverflow(page)
  await saveScreenshot(page, 'desktop-chat-1600x1000.png')
  await page.getByRole('button', { name: '搜索知识库和对话' }).click()
  await expect(page.getByPlaceholder('搜索知识库或对话')).toBeVisible()
  await page.getByRole('link', { name: '资料管理' }).click()
  await expect(page.getByPlaceholder('搜索知识库或对话')).toHaveCount(0)

  await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible({ timeout: 20_000 })
  await expect(activeProject).toHaveClass(/active/)
  await expect(activeProject.locator('.start-chat-link')).not.toHaveClass(/active/)
  await expect(activeProject.locator('.conversation-row.active')).toHaveCount(0)
  await expect(page.locator('.folder-panel')).toBeVisible()
  await expect(page.locator('.source-aside')).toBeVisible()
  await assertNoHorizontalOverflow(page)
  await saveScreenshot(page, 'desktop-documents-1600x1000.png')

  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible({ timeout: 20_000 })
  const wideFolderBox = await page.locator('.folder-panel').boundingBox()
  const wideToolsBox = await page.locator('.source-aside').boundingBox()
  expect(Math.abs(wideFolderBox!.y - wideToolsBox!.y)).toBeLessThanOrEqual(1)
  await assertNoHorizontalOverflow(page)

  await page.setViewportSize({ width: 1024, height: 768 })
  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible({ timeout: 20_000 })
  const compactMainBox = await page.locator('.document-main').boundingBox()
  const compactToolsBox = await page.locator('.source-aside').boundingBox()
  expect(compactToolsBox!.y).toBeGreaterThan(compactMainBox!.y)
  await assertNoHorizontalOverflow(page)

  await page.goto(chatPath)
  await page.evaluate(() => localStorage.setItem('layout.sidebarCollapsed', 'true'))
  await page.reload()
  await expect(page.locator('.sidebar')).toHaveCSS('width', '60px')
  await expect(page.locator('.chat-main')).toBeVisible({ timeout: 20_000 })
  await assertNoHorizontalOverflow(page)
  await saveScreenshot(page, 'collapsed-sidebar-1024x768.png')

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  await expect(page.getByRole('button', { name: '打开导航' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '打开导航' }).click()
  await expect(page.locator('.app-shell')).toHaveClass(/mobile-sidebar-open/)
  const mobileSidebar = page.getByRole('complementary', { name: '全局导航' })
  await expect.poll(async () => (await mobileSidebar.boundingBox())?.x).toBe(0)
  expect((await mobileSidebar.boundingBox())!.width).toBeGreaterThanOrEqual(280)
  await expect(mobileSidebar.getByRole('link', { name: knowledgeBase.name, exact: true })).toBeVisible({ timeout: 20_000 })
  await expect(mobileSidebar.locator('.account-avatar')).toHaveCSS('display', 'grid')
  await assertNoHorizontalOverflow(page)
  await saveScreenshot(page, 'mobile-drawer-390x844.png')

  await page.keyboard.press('Escape')
  await expect(page.locator('.app-shell')).not.toHaveClass(/mobile-sidebar-open/)
  await expect(page.getByRole('button', { name: '打开导航' })).toBeFocused()
  await page.getByRole('button', { name: '打开导航' }).click()
  await page.getByRole('button', { name: '关闭导航' }).click({ position: { x: 380, y: 400 } })
  await expect(page.locator('.app-shell')).not.toHaveClass(/mobile-sidebar-open/)
  await expect(page.getByRole('button', { name: '打开导航' })).toBeFocused()
  await page.getByRole('button', { name: '打开导航' }).click()
  await page.getByRole('link', { name: '概览' }).click()
  await expect(page).toHaveURL('/')
  await expect(page.locator('.app-shell')).not.toHaveClass(/mobile-sidebar-open/)

  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  await expect(page.getByRole('button', { name: '文件夹', exact: true })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '文件夹', exact: true }).click()
  await expect(page.locator('.documents-layout')).toHaveClass(/folder-panel-open/)
  await expect(page.locator('.folder-panel')).toBeVisible()
})
