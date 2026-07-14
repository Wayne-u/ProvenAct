import { csrfToken, expect, test } from './auth'

test('validates folders, chat scope controls and model routing', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '你的本地知识工作台' })).toBeVisible()

  const response = await page.request.get('/api/knowledge-bases')
  expect(response.ok()).toBeTruthy()
  const [knowledgeBase] = await response.json()
  expect(knowledgeBase).toBeTruthy()

  const folderName = `RAG 验收 ${Date.now()}`
  const created = await page.request.post(`/api/knowledge-bases/${knowledgeBase.id}/folders`, {
    headers: { 'X-CSRF-Token': csrfToken! },
    data: { name: folderName, parent_id: null },
  })
  expect(created.status()).toBe(201)
  const folder = await created.json()

  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible()
  await expect(page.getByText(folderName)).toBeVisible()
  await page.getByRole('button', { name: `${folderName} 文件夹操作` }).click()
  await expect(page.getByRole('button', { name: '重命名' })).toBeVisible()
  await expect(page.getByRole('button', { name: '移动' })).toBeVisible()
  await expect(page.getByRole('button', { name: '移入回收站' }).first()).toBeVisible()
  await expect(page.getByRole('button', { name: '选择并同步' })).toBeVisible()

  await page.goto(`/kb/${knowledgeBase.id}/chat`)
  await expect(page.getByText('范围：全部资料')).toHaveCount(0)
  const composer = page.getByPlaceholder(/输入问题/)
  await composer.fill('@')
  await expect(page.locator('.mention-menu')).toBeVisible()
  await page.locator('.mention-menu button', { hasText: `@${folderName}` }).click()
  await expect(composer).toHaveValue(`@${folderName} `)
  await expect(page.locator('.mention-menu')).toBeHidden()

  await composer.fill('/help')
  await composer.press('Enter')
  await expect(page.locator('.command-feedback')).toContainText('/agent')

  await composer.fill(`/agent @${folderName} `)
  await composer.press('Enter')
  await expect(page.getByRole('button', { name: '深度研究', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('dialog', { name: '深度研究设置' })).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/kb/${knowledgeBase.id}/chat$`))

  await page.goto('/settings')
  await expect(page.getByRole('heading', { name: '模型设置' })).toBeVisible()
  await expect(page.getByText('最大输出 Token')).toBeVisible()
  await expect(page.getByText('知识库规划与兜底模型')).toHaveCount(0)

  const removed = await page.request.post('/api/trash', {
    headers: { 'X-CSRF-Token': csrfToken! },
    data: { document_ids: [], folder_ids: [folder.id] },
  })
  expect(removed.status()).toBe(204)
})

test('keeps primary pages usable in a portrait viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const response = await page.request.get('/api/knowledge-bases')
  const [knowledgeBase] = await response.json()
  for (const path of [
    `/kb/${knowledgeBase.id}/documents`,
    `/kb/${knowledgeBase.id}/chat`,
    '/evaluations',
    '/settings',
  ]) {
    await page.goto(path)
    await expect(page.locator('main.main-content')).toBeVisible()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(overflow, `${path} has horizontal overflow`).toBeLessThanOrEqual(1)
  }
  await page.goto(`/kb/${knowledgeBase.id}/documents`)
  const documentMain = page.locator('.document-main')
  const mainTop = (await documentMain.boundingBox())!.y
  const tableScroll = await page.locator('.document-table').evaluate((element) => {
    element.scrollLeft = element.scrollWidth
    return { clientWidth: element.clientWidth, scrollWidth: element.scrollWidth, scrollLeft: element.scrollLeft }
  })
  expect(tableScroll.scrollWidth).toBeGreaterThan(tableScroll.clientWidth)
  expect(tableScroll.scrollLeft).toBeGreaterThan(0)
  await page.getByRole('button', { name: '文件夹', exact: true }).click()
  await expect(page.locator('.folder-panel')).toBeVisible()
  expect(await page.locator('.folder-panel').evaluate((element) => getComputedStyle(element).position)).toBe('fixed')
  expect((await documentMain.boundingBox())!.y).toBe(mainTop)
  await page.locator('.folder-panel-close').click()
  await expect(page.locator('.folder-panel')).toBeHidden()
  await page.goto('/agents')
  await expect(page.getByText('研究 Agent')).toHaveCount(0)
})

test('manages knowledge base sources, navigation and sidebar conversation history', async ({ page }) => {
  test.setTimeout(180_000)
  const headers = { 'X-CSRF-Token': csrfToken! }
  const kbName = `侧栏验收 ${Date.now()}`
  let kb: { id: string; name: string } | undefined
  try {
    await page.goto('/')
    await page.getByRole('button', { name: '新建知识库' }).click()
    const createDialog = page.locator('.modal').filter({ hasText: '新建知识库' })
    await createDialog.getByLabel('名称').fill(kbName)
    await createDialog.getByLabel('说明').fill('验证资料入口与会话侧栏')
    await createDialog.getByRole('button', { name: '创建并开始导入' }).click()
    await expect(page).toHaveURL(/\/kb\/[^/]+\/documents$/, { timeout: 20_000 })
    const knowledgeBases = await (await page.request.get('/api/knowledge-bases')).json()
    kb = knowledgeBases.find((item: { name: string }) => item.name === kbName)
    expect(kb).toBeTruthy()

    await expect(page.getByRole('heading', { name: '资料文件夹' })).toBeVisible({ timeout: 20_000 })
    await page.getByPlaceholder('新标签名称').fill('浏览器验收标签')
    await page.getByRole('button', { name: '创建标签' }).click()
    const tag = page.locator('.tag-filter-button').filter({ hasText: '浏览器验收标签' })
    await expect(tag).toBeVisible()
    await tag.click()
    await expect(tag).toHaveAttribute('aria-pressed', 'true')
    await tag.click()
    await expect(tag).toHaveAttribute('aria-pressed', 'false')

    await page.getByPlaceholder('https://…').fill('https://example.com')
    await page.getByRole('button', { name: '导入当前文件夹' }).click()
    await expect.poll(async () => {
      const documents = await (await page.request.get(`/api/knowledge-bases/${kb!.id}/documents`)).json()
      return documents.items.find((item: { name: string }) => item.name === 'Example Domain')?.status
    }, { timeout: 90_000 }).toBe('succeeded')

    await page.goto('/')
    const card = page.locator('.kb-card').filter({ hasText: kbName })
    await card.locator('.kb-card-link').click()
    await expect(page).toHaveURL(`/kb/${kb!.id}/documents`)
    await page.goto('/')
    await page.locator('.kb-card').filter({ hasText: kbName }).getByRole('link', { name: '开始问答' }).click()
    await expect(page).toHaveURL(`/kb/${kb!.id}/chat`)
    expect(await (await page.request.get(`/api/conversations?knowledge_base_id=${kb!.id}`)).json()).toHaveLength(0)

    for (let index = 1; index <= 6; index += 1) {
      const created = await page.request.post('/api/conversations', {
        headers,
        data: { knowledge_base_id: kb!.id, title: `侧栏会话 ${index}` },
      })
      expect(created.status()).toBe(201)
    }
    await page.reload()
    const project = page.locator('.project-item').filter({ has: page.getByRole('link', { name: kbName, exact: true }) })
    await expect(project.locator('.conversation-row')).toHaveCount(5)
    await project.getByRole('button', { name: '展开显示（6）' }).click()
    await expect(project.locator('.conversation-row')).toHaveCount(6)

    const target = project.locator('.conversation-row').filter({ hasText: '侧栏会话 6' })
    await target.hover()
    await target.getByRole('button', { name: '重命名 侧栏会话 6' }).click()
    const renameDialog = page.getByRole('dialog', { name: '重命名会话' })
    await renameDialog.getByLabel('名称').fill('已重命名会话')
    await renameDialog.getByRole('button', { name: '保存' }).click()
    await expect(project.locator('.conversation-row').first()).toContainText('已重命名会话')

    await project.getByRole('link', { name: '已重命名会话' }).click()
    await expect(page).toHaveURL(/\/chat\/[^/]+$/)
    const renamed = project.locator('.conversation-row').filter({ hasText: '已重命名会话' })
    await renamed.hover()
    await renamed.getByRole('button', { name: '删除 已重命名会话' }).click()
    await page.getByRole('dialog', { name: '删除会话' }).getByRole('button', { name: '确认删除' }).click()
    await expect(page).toHaveURL(`/kb/${kb!.id}/chat`)
    await expect(project.getByRole('link', { name: '已重命名会话' })).toHaveCount(0)
    expect(await (await page.request.get(`/api/conversations?knowledge_base_id=${kb!.id}`)).json()).toHaveLength(5)

    await project.getByRole('link', { name: kbName, exact: true }).click()
    await expect(page).toHaveURL(`/kb/${kb!.id}/documents`)
    await page.goto('/')
    const tempCard = page.locator('.kb-card').filter({ hasText: kbName })
    await tempCard.getByRole('button', { name: '删除知识库' }).click()
    await page.getByRole('dialog', { name: '删除知识库' }).getByRole('button', { name: '确认删除' }).click()
    await expect(tempCard).toHaveCount(0)
    kb = undefined
  } finally {
    if (kb) {
      const removed = await page.request.delete(`/api/knowledge-bases/${kb.id}`, { headers })
      expect(removed.status()).toBe(204)
    }
  }
})

test('runs a scoped mixed-document workflow end to end', async ({ page }) => {
  test.setTimeout(600_000)
  const headers = { 'X-CSRF-Token': csrfToken! }
  const kbName = `RAG 浏览器验收 ${Date.now()}`
  const kbResponse = await page.request.post('/api/knowledge-bases', {
    headers,
    data: { name: kbName, description: '浏览器端到端临时数据' },
  })
  expect(kbResponse.status()).toBe(201)
  const kb = await kbResponse.json()
  try {
    const folderResponse = await page.request.post(`/api/knowledge-bases/${kb.id}/folders`, {
      headers,
      data: { name: '验收资料', parent_id: null },
    })
    const folder = await folderResponse.json()
    const fixtures = [
      {
        name: '启动手册.md',
        path: '操作手册/启动手册.md',
        mimeType: 'text/markdown',
        body: '# 安全启动\n生产环境的安全启动命令是 `pwsh scripts/start.ps1`。\n\n## 校准表\n| 模式 | 误差 |\n|---|---|\n| TCXO | 0.5 ppm |',
      },
      {
        name: '时钟模块.md',
        path: '项目文档/时钟模块.md',
        mimeType: 'text/markdown',
        body: '# 时钟模块\n时钟模块先读取温度传感器，再应用二次多项式补偿。',
      },
      {
        name: 'clock.py',
        path: '代码库/clock.py',
        mimeType: 'text/x-python',
        body: 'class Clock:\n    def compensate(self, temperature):\n        return 0.02 * temperature ** 2\n',
      },
    ]
    const previewResponse = await page.request.post(`/api/knowledge-bases/${kb.id}/directory-imports/preview`, {
      headers,
      multipart: {
        folder_id: folder.id,
        relative_paths: `验收资料/${fixtures[0].path}`,
        files: { name: fixtures[0].name, mimeType: fixtures[0].mimeType, buffer: Buffer.from(fixtures[0].body) },
      },
    })
    expect(previewResponse.status()).toBe(201)
    const preview = await previewResponse.json()
    expect(preview.summary).toEqual({ new: 1 })
    expect((await page.request.post(`/api/directory-imports/${preview.id}/apply`, { headers })).status()).toBe(202)
    for (const fixture of fixtures.slice(1)) {
      const upload = await page.request.post(`/api/knowledge-bases/${kb.id}/documents`, {
        headers,
        multipart: {
          folder_id: folder.id,
          relative_paths: fixture.path,
          files: { name: fixture.name, mimeType: fixture.mimeType, buffer: Buffer.from(fixture.body) },
        },
      })
      expect(upload.status()).toBe(202)
    }
    await expect.poll(async () => {
      const response = await page.request.get(`/api/knowledge-bases/${kb.id}/documents`)
      const documents = await response.json()
      return documents.items.map((item: { status: string }) => item.status)
    }, { timeout: 90_000 }).toEqual(['succeeded', 'succeeded', 'succeeded'])

    const indexedDocuments = await (await page.request.get(`/api/knowledge-bases/${kb.id}/documents`)).json()
    const startupDocument = indexedDocuments.items.find((item: { name: string }) => item.name === '启动手册.md')
    const replacement = await page.request.post(`/api/knowledge-bases/${kb.id}/documents`, {
      headers,
      multipart: {
        folder_id: startupDocument.primary_folder_id,
        relative_paths: '启动手册.md',
        conflict_mode: 'replace',
        files: {
          name: '启动手册.md',
          mimeType: 'text/markdown',
          buffer: Buffer.from('# 安全启动\n生产环境确认后的安全启动命令仍是 `pwsh scripts/start.ps1`。'),
        },
      },
    })
    expect(replacement.status()).toBe(202)
    await expect.poll(async () => {
      const versions = await (await page.request.get(`/api/documents/${startupDocument.id}/versions`)).json()
      return versions.filter((item: { status: string }) => item.status === 'succeeded').length
    }, { timeout: 90_000 }).toBe(2)

    await page.goto('/retrieval')
    await page.locator('.search-console select').selectOption(kb.id)
    await page.getByRole('button', { name: '@验收资料 3', exact: true }).click()
    await page.getByPlaceholder(/例如：/).fill('安全启动命令是什么')
    await page.getByRole('button', { name: '运行检索' }).click()
    await expect(page.locator('.trace-section').filter({ hasText: '实际入模证据' })).toContainText(/[1-9] 项/, { timeout: 240_000 })
    await expect(page.getByText('启动手册.md').first()).toBeVisible()

    const conversationsBefore = await page.request.get(`/api/conversations?knowledge_base_id=${kb.id}`)
    expect((await conversationsBefore.json())).toHaveLength(0)
    await page.goto(`/kb/${kb.id}/chat`)
    await expect(page).toHaveURL(new RegExp(`/kb/${kb.id}/chat$`))
    const stillEmpty = await page.request.get(`/api/conversations?knowledge_base_id=${kb.id}`)
    expect((await stillEmpty.json())).toHaveLength(0)
    const composer = page.getByPlaceholder(/输入问题/)
    await composer.fill('@验收资料')
    await page.getByRole('option', { name: '@验收资料 3', exact: true }).click()
    await composer.pressSequentially('安全启动命令是什么？')
    await page.locator('.send-button').click()
    await expect(page).toHaveURL(new RegExp(`/kb/${kb.id}/chat/[^/]+$`), { timeout: 15_000 })
    await expect.poll(async () => {
      const response = await page.request.get(`/api/conversations?knowledge_base_id=${kb.id}`)
      return (await response.json()).length
    }).toBe(1)
    await expect(page.locator('.message.assistant .citation-chips a').first()).toBeVisible({ timeout: 120_000 })
    await expect(page.locator('.message.assistant .message-model').last()).not.toBeEmpty()
    await expect(page.getByText(/范围：@验收资料/)).toBeVisible({ timeout: 15_000 })
    await page.getByRole('button', { name: '清除范围' }).click()
    await expect(page.getByText('范围：全部资料')).toHaveCount(0)

    const datasetResponse = await page.request.post('/api/evaluations/datasets', {
      headers,
      data: { knowledge_base_id: kb.id, name: '浏览器验收集' },
    })
    const dataset = await datasetResponse.json()
    const caseResponse = await page.request.post(`/api/evaluations/datasets/${dataset.id}/cases`, {
      headers,
      data: {
        question: '安全启动命令是什么？',
        reference_answer: 'pwsh scripts/start.ps1',
        answerable: true,
        retrieval_folder_ids: [folder.id],
        tags: ['manual'],
        status: 'draft',
      },
    })
    const evaluationCase = await caseResponse.json()
    await page.goto('/evaluations')
    await page.getByLabel('知识库', { exact: true }).selectOption(kb.id)
    await page.getByLabel('当前评测集').selectOption(dataset.id)
    await expect(page.getByText('安全启动命令是什么？').first()).toBeVisible()
    await page.getByRole('button', { name: '审核通过' }).click()
    await expect.poll(async () => {
      const reviewed = await page.request.get(`/api/evaluations/datasets/${dataset.id}/cases`)
      return (await reviewed.json()).find((item: { id: string }) => item.id === evaluationCase.id).status
    }).toBe('approved')

    const runButton = page.getByRole('button', { name: '运行评测' })
    await expect(runButton).toBeEnabled()
    await runButton.click()
    await expect.poll(async () => {
      const response = await page.request.get(`/api/evaluations/runs?dataset_id=${dataset.id}`)
      return (await response.json())[0]?.status
    }, { timeout: 120_000 }).toBe('succeeded')

    const conversations = await (await page.request.get(`/api/conversations?knowledge_base_id=${kb.id}`)).json()
    const researchResponse = await page.request.post(`/api/conversations/${conversations[0].id}/runs`, {
      headers,
      data: {
        mode: 'deep_research',
        content: '总结安全启动方式',
        retrieval_folder_ids: [folder.id],
        scope_action: 'set',
        max_parallel_agents: 3,
        max_tool_calls: 16,
      },
    })
    expect(researchResponse.status()).toBe(202)
    const research = (await researchResponse.json()).run
    expect(research.retrieval_folder_ids).toEqual([folder.id])
    expect(research.mode).toBe('deep_research')
    await page.request.post(`/api/runs/${research.id}/cancel`, { headers })

    const renamed = await page.request.patch(`/api/folders/${folder.id}`, {
      headers,
      data: { name: '验收资料已更新' },
    })
    expect(renamed.status()).toBe(200)
    expect((await renamed.json()).name).toBe('验收资料已更新')
    expect((await page.request.post('/api/trash', {
      headers,
      data: { document_ids: [startupDocument.id], folder_ids: [] },
    })).status()).toBe(204)
    expect((await page.request.post('/api/trash/restore', {
      headers,
      data: { document_ids: [startupDocument.id], folder_ids: [] },
    })).status()).toBe(204)
    expect((await page.request.post('/api/trash', {
      headers,
      data: { document_ids: [startupDocument.id], folder_ids: [] },
    })).status()).toBe(204)
    expect((await page.request.post('/api/trash/purge', {
      headers,
      data: { document_ids: [startupDocument.id], folder_ids: [] },
    })).status()).toBe(202)
  } finally {
    const removed = await page.request.delete(`/api/knowledge-bases/${kb.id}`, { headers })
    expect(removed.status()).toBe(204)
  }
})
