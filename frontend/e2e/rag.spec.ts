import { expect, test, csrfToken } from './auth'
import {
  createProject,
  createProjectFixture,
  disposeProject,
  selectProjectFolder,
} from './project-fixture'

test('creates a local project and exposes the zero-knowledge agent baseline', async ({ page }) => {
  test.setTimeout(90_000)
  const fixture = createProjectFixture()
  try {
    await page.goto('/knowledge-bases')
    await selectProjectFolder(page, fixture.rootPath)
    await expect(page).toHaveURL(/\/projects\/[^/]+\/chat$/)

    const projects = await (await page.request.get('/api/projects')).json()
    const project = projects.find((item: { root_path: string }) => item.root_path === fixture.rootPath)
    expect(project).toBeTruthy()
    fixture.projectId = project.id

    await expect(page.getByText('未挂载知识库')).toBeVisible()
    await expect(page.getByText('开始处理这个项目')).toBeVisible()
    const composer = page.getByRole('textbox', { name: '随心输入' })
    await expect(composer).toBeEnabled()
    await expect(page.getByText(/WorkspacePicker|停用代码工具/)).toHaveCount(0)

    await composer.fill('@项目/')
    const projectMention = page.getByRole('option', { name: /@项目\/src/ })
    await expect(projectMention).toBeVisible()
    await projectMention.click()
    await expect(composer).toHaveValue('@项目/src ')

    await composer.fill('@知识库/')
    await expect(page.locator('.mention-menu')).toHaveCount(0)
    await composer.fill('')

    await expect(page.getByRole('button', { name: '深度研究', exact: true })).toHaveCount(0)
    const contextButton = page.getByRole('button', { name: '查看上下文' })
    await expect(contextButton.locator('.context-ring-value')).toBeVisible()
    await contextButton.click()
    const contextDialog = page.getByRole('dialog', { name: '上下文预算' })
    await expect(contextDialog.getByText('会话上下文')).toBeVisible()
    await expect(contextDialog.getByText('语义状态')).not.toBeVisible()
    await contextDialog.getByText('详情', { exact: true }).click()
    await expect(contextDialog.getByText('语义状态')).toBeVisible()
    await expect(page.getByRole('button', { name: '发送' })).toBeDisabled()
    await composer.fill('只使用项目代码分析测试结构')
    await expect(page.getByRole('button', { name: '发送' })).toBeEnabled()
  } finally {
    await disposeProject(page.request, csrfToken!, fixture)
  }
})

test('mounts multiple knowledge bases and submits stable structured scope ids', async ({ page }) => {
  test.setTimeout(90_000)
  const fixture = createProjectFixture()
  const headers = { 'X-CSRF-Token': csrfToken! }
  const suffix = Date.now()
  const knowledgeBases: Array<{ id: string; name: string }> = []
  try {
    const project = await createProject(page.request, csrfToken!, fixture, `多库项目 ${suffix}`)
    for (const name of [`方法库 A ${suffix}`, `方法库 B ${suffix}`]) {
      const response = await page.request.post('/api/knowledge-bases', {
        headers,
        data: { name, description: 'Stage 3 多知识库挂载验收' },
      })
      expect(response.status()).toBe(201)
      knowledgeBases.push(await response.json())
    }

    const testKnowledgeBaseIds = new Set(knowledgeBases.map(({ id }) => id))
    await page.route('**/api/knowledge-bases', async (route) => {
      const response = await route.fetch()
      const items = await response.json()
      await route.fulfill({
        response,
        json: items.map((item: { id: string }) => testKnowledgeBaseIds.has(item.id)
          ? { ...item, retrieval_available: true, retrieval_unavailable_reason: null, rag_state: 'ready' }
          : item),
      })
    })

    await page.goto(`/projects/${project.id}/chat`)
    await page.getByRole('button', { name: '项目设置' }).click()
    const dialog = page.getByRole('dialog', { name: '项目设置' })
    await dialog.getByRole('button', { name: '知识库' }).click()
    for (const knowledgeBase of knowledgeBases) {
      await dialog.getByRole('checkbox', { name: new RegExp(knowledgeBase.name) }).check()
    }
    await dialog.getByRole('button', { name: '保存挂载关系' }).click()
    await dialog.getByRole('button', { name: '关闭项目设置' }).click()
    for (const knowledgeBase of knowledgeBases) {
      await expect(page.locator('.project-mount-summary')).toContainText(knowledgeBase.name)
    }

    const mounted = await (await page.request.get('/api/projects')).json()
    const persisted = mounted.find((item: { id: string }) => item.id === project.id)
    expect(persisted.knowledge_bases.map((item: { id: string }) => item.id).sort())
      .toEqual(knowledgeBases.map((item) => item.id).sort())

    const composer = page.getByRole('textbox', { name: '随心输入' })
    for (const knowledgeBase of knowledgeBases) {
      await composer.fill(`${await composer.inputValue()}@知识库/`)
      await page.getByRole('option', {
        name: `@知识库/${knowledgeBase.name} 知识库`,
        exact: true,
      }).click()
    }
    await expect(composer).toHaveValue(
      `@知识库/${knowledgeBases[0].name} @知识库/${knowledgeBases[1].name} `,
    )

    const contextRequest = page.waitForRequest((request) => (
      request.url().includes(`/api/projects/${project.id}/context-preview`)
      && request.method() === 'POST'
      && request.postDataJSON().references.length === 2
    ))
    await page.getByRole('button', { name: '查看上下文' }).click()
    await page.getByRole('button', { name: '刷新上下文预算' }).click()
    const submitted = await contextRequest
    expect(submitted.postDataJSON().references).toEqual(knowledgeBases.map(({ id }) => ({
      kind: 'knowledge_base',
      knowledge_base_id: id,
    })))
  } finally {
    for (const knowledgeBase of knowledgeBases) {
      const removed = await page.request.delete(`/api/knowledge-bases/${knowledgeBase.id}`, { headers })
      expect(removed.status()).toBe(204)
    }
    await disposeProject(page.request, csrfToken!, fixture)
  }
})

test('configures a search provider and project network policy', async ({ page }) => {
  test.setTimeout(60_000)
  const fixture = createProjectFixture()
  const headers = { 'X-CSRF-Token': csrfToken! }
  try {
    const project = await createProject(page.request, csrfToken!, fixture, '联网项目')
    await page.goto('/settings')
    await page.getByRole('button', { name: '联网', exact: true }).click()
    const provider = page.locator('.network-provider-card').filter({ hasText: 'Tavily' })
    const providerCards = page.locator('.network-provider-card')
    await expect(providerCards).toHaveCount(2)
    const firstCard = await providerCards.nth(0).boundingBox()
    const secondCard = await providerCards.nth(1).boundingBox()
    expect(firstCard).not.toBeNull()
    expect(secondCard).not.toBeNull()
    expect(Math.abs(secondCard!.y - firstCard!.y)).toBeLessThan(3)
    expect(secondCard!.x).toBeGreaterThan(firstCard!.x)
    await expect(provider.getByText('尚未配置 API Key')).toBeVisible()
    await provider.getByRole('button', { name: '设置 Key' }).click()
    const keyInput = provider.getByLabel('Tavily API Key')
    await keyInput.fill('e2e-tavily-key')
    await provider.getByRole('button', { name: '保存 Key' }).click()
    await expect(provider.getByText('API Key 已安全保存')).toBeVisible()
    await expect(keyInput).toHaveCount(0)
    await expect(provider.getByText('••••••••••••••')).toBeVisible()
    const eye = provider.getByRole('button', { name: '显示 API Key' })
    await eye.click()
    await expect(provider.getByText('e2e-tavily-key')).toBeVisible()
    await provider.getByRole('button', { name: '隐藏 API Key' }).click()
    await expect(provider.getByText('••••••••••••••')).toBeVisible()
    await provider.getByRole('button', { name: '替换 Key' }).click()
    const replacementInput = provider.getByLabel('Tavily API Key')
    await expect(replacementInput).toBeVisible()
    await provider.getByRole('button', { name: '取消' }).click()
    await expect(replacementInput).toHaveCount(0)
    await provider.getByRole('switch', { name: '启用 Tavily' }).click()
    await expect(provider.getByRole('switch', { name: '禁用 Tavily' })).toBeVisible()

    const providers = await (await page.request.get('/api/network/providers')).json()
    const tavily = providers.find((item: { provider: string }) => item.provider === 'tavily')
    expect(tavily).toMatchObject({ enabled: true, configured: true })
    expect(JSON.stringify(tavily)).not.toContain('e2e-tavily-key')

    await page.goto(`/projects/${project.id}/chat`)
    await page.getByRole('button', { name: '项目设置' }).click()
    const dialog = page.getByRole('dialog', { name: '项目设置' })
    await dialog.getByRole('button', { name: '联网', exact: true }).click()
    await expect(dialog.getByRole('switch', { name: '项目联网' })).toHaveAttribute('aria-checked', 'true')
    await expect(dialog.getByRole('switch', { name: '网页搜索' })).toHaveAttribute('aria-checked', 'true')
    await expect(dialog.getByRole('switch', { name: '网页抓取' })).toHaveAttribute('aria-checked', 'true')
    await dialog.getByLabel('搜索模式').click()
    await dialog.getByRole('option', { name: '深入' }).click()
    await dialog.getByLabel('安全搜索').click()
    await dialog.getByRole('option', { name: '严格' }).click()
    await dialog.getByLabel('禁止访问的域名').fill('Example.com\nnews.example.org')
    await dialog.getByRole('button', { name: '保存设置' }).click()

    await expect.poll(async () => {
      const response = await page.request.get(`/api/projects/${project.id}/network`)
      const value = await response.json()
      return {
        enabled: value.enabled,
        search_mode: value.search_mode,
        safe_search: value.safe_search,
        blocked_domains: value.blocked_domains,
        search_available: value.search_available,
        fetch_available: value.fetch_available,
      }
    }).toEqual({
      enabled: true,
      search_mode: 'deep',
      safe_search: 'strict',
      blocked_domains: ['example.com', 'news.example.org'],
      search_available: true,
      fetch_available: true,
    })

    await page.goto('/settings')
    await page.getByRole('button', { name: '联网', exact: true }).click()
    const configured = page.locator('.network-provider-card').filter({ hasText: 'Tavily' })
    await configured.getByRole('button', { name: '清除' }).click()
    await expect(configured.getByText('尚未配置 API Key')).toBeVisible()
  } finally {
    await page.request.put('/api/network/providers/tavily', {
      headers,
      data: { enabled: false, clear_api_key: true },
    })
    await disposeProject(page.request, csrfToken!, fixture)
  }
})

test('keeps conversations under their owning project', async ({ page }) => {
  const left = createProjectFixture()
  const right = createProjectFixture()
  try {
    const leftProject = await createProject(page.request, csrfToken!, left, '归属项目 A')
    const rightProject = await createProject(page.request, csrfToken!, right, '归属项目 B')
    const created = await page.request.post(`/api/projects/${leftProject.id}/conversations`, {
      headers: { 'X-CSRF-Token': csrfToken! },
      data: { title: '只属于项目 A' },
    })
    expect(created.status()).toBe(201)
    const conversation = await created.json()

    await page.goto(`/projects/${leftProject.id}/chat/${conversation.id}`)
    await expect(page.getByText('只属于项目 A').first()).toBeVisible()
    await expect(page.getByRole('link', { name: '只属于项目 A' })).toHaveAttribute(
      'href',
      `/projects/${leftProject.id}/chat/${conversation.id}`,
    )

    const leftConversations = await (await page.request.get(`/api/conversations?project_id=${leftProject.id}`)).json()
    const rightConversations = await (await page.request.get(`/api/conversations?project_id=${rightProject.id}`)).json()
    expect(leftConversations.map((item: { id: string }) => item.id)).toContain(conversation.id)
    expect(rightConversations).toHaveLength(0)

    await page.goto(`/projects/${rightProject.id}/chat/${conversation.id}`)
    await expect(page.getByRole('heading', { name: '对话不属于当前项目' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: '随心输入' })).toHaveCount(0)
  } finally {
    await disposeProject(page.request, csrfToken!, left)
    await disposeProject(page.request, csrfToken!, right)
  }
})
