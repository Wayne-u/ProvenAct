import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test, csrfToken } from './auth'
import { createProject, createProjectFixture, disposeProject } from './project-fixture'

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

test('verifies the responsive project-first shell', async ({ page }) => {
  const fixture = createProjectFixture()
  try {
    const project = await createProject(page.request, csrfToken!, fixture, '响应式项目')
    await page.setViewportSize({ width: 1600, height: 1000 })
    await page.goto(`/projects/${project.id}/chat`)
    await page.evaluate(() => localStorage.setItem('layout.sidebarCollapsed', 'false'))
    await page.reload()

    await expect(page.locator('.sidebar')).toHaveCSS('width', '272px')
    await expect(page.locator('.chat-main')).toBeVisible()
    await expect(page.getByText('未挂载知识库')).toBeVisible()
    await expect(page.getByText('后端已连接')).toBeVisible()
    await assertNoHorizontalOverflow(page)
    await saveScreenshot(page, 'desktop-project-chat-1600x1000.png')

    await page.getByRole('button', { name: '搜索项目和对话' }).click()
    await expect(page.getByPlaceholder('搜索项目或对话')).toBeVisible()
    await page.getByRole('link', { name: '知识库' }).click()
    await expect(page.getByPlaceholder('搜索项目或对话')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: '你的本地知识工作台' })).toBeVisible()

    const knowledgeBases = await (await page.request.get('/api/knowledge-bases')).json()
    if (knowledgeBases[0]) {
      await page.goto(`/knowledge-bases/${knowledgeBases[0].id}/documents`)
      await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible({ timeout: 20_000 })
      await assertNoHorizontalOverflow(page)
      await saveScreenshot(page, 'desktop-documents-1600x1000.png')
    }

    await page.setViewportSize({ width: 1024, height: 768 })
    await page.goto(`/projects/${project.id}/chat`)
    await page.evaluate(() => localStorage.setItem('layout.sidebarCollapsed', 'true'))
    await page.reload()
    await expect(page.locator('.sidebar')).toHaveCSS('width', '60px')
    await expect(page.locator('.chat-main')).toBeVisible()
    await assertNoHorizontalOverflow(page)

    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(`/projects/${project.id}/chat`)
    await expect(page.getByRole('button', { name: '打开导航' })).toBeVisible()
    await page.getByRole('button', { name: '打开导航' }).click()
    const mobileSidebar = page.getByRole('complementary', { name: '全局导航' })
    await expect.poll(async () => (await mobileSidebar.boundingBox())?.x).toBe(0)
    expect((await mobileSidebar.boundingBox())!.width).toBeGreaterThanOrEqual(280)
    await expect(mobileSidebar.getByRole('link', { name: project.name, exact: true })).toBeVisible()
    await assertNoHorizontalOverflow(page)
    await saveScreenshot(page, 'mobile-project-drawer-390x844.png')

    await page.keyboard.press('Escape')
    await expect(page.locator('.app-shell')).not.toHaveClass(/mobile-sidebar-open/)
    await expect(page.getByRole('button', { name: '打开导航' })).toBeFocused()
  } finally {
    await disposeProject(page.request, csrfToken!, fixture)
  }
})
