import { expect, test } from '@playwright/test'

test('opens the secured application entry', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '登录 ProvenAct' })).toBeVisible()
  await expect(page.getByLabel('用户名')).toHaveValue('admin')
})
