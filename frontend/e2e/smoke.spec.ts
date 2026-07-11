import { expect, test } from '@playwright/test'

test('opens the local knowledge dashboard', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '你的本地知识工作台' })).toBeVisible()
  await expect(page.getByText('数据留在本机')).toBeVisible()
})

