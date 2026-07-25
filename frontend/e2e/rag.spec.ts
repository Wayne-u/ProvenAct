import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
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
    const composer = page.getByPlaceholder(/输入问题/)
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
    await expect(page.locator('.composer-actions > .context-control + .send-button')).toBeVisible()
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

    const composer = page.getByPlaceholder(/输入问题/)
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

test('views, toggles, and explicitly invokes a project Skill', async ({ page }) => {
  test.setTimeout(120_000)
  const fixture = createProjectFixture()
  const skillRoot = resolve(fixture.rootPath, '.claude', 'skills', 'review')
  const headers = { 'X-CSRF-Token': csrfToken! }
  let profileId = ''
  mkdirSync(skillRoot, { recursive: true })
  writeFileSync(resolve(skillRoot, 'SKILL.md'), [
    '---',
    'name: review',
    'description: 检查项目代码',
    "version: '1'",
    'argument-hint: "[范围]"',
    'allowed-tools: [read_file]',
    '---',
    '',
    '# 审查流程',
    '',
    'REVIEW_BODY_MARKER',
    '',
    '读取目标文件并报告问题。',
  ].join('\n'))
  try {
    const profileResponse = await page.request.post('/api/model-profiles', {
      headers,
      data: {
        name: `Skill E2E ${Date.now()}`,
        kind: 'chat',
        provider: 'openai_compatible',
        base_url: process.env.E2E_SKILL_MODEL_URL,
        model: 'skill-e2e',
        context_window: 32_000,
        max_output_tokens: 1_024,
        api_key: 'skill-e2e-key',
      },
    })
    expect(profileResponse.status()).toBe(201)
    profileId = (await profileResponse.json()).id
    const project = await createProject(page.request, csrfToken!, fixture, 'Skill 项目')
    await page.goto(`/projects/${project.id}/chat`)
    await page.getByRole('button', { name: '项目设置' }).click()
    let dialog = page.getByRole('dialog', { name: '项目设置' })
    await expect(dialog.getByText('review', { exact: true }).first()).toBeVisible()
    await expect(dialog.getByText('skill-creator', { exact: true }).first()).toBeVisible()
    await expect(dialog.getByText('skill-installer', { exact: true }).first()).toBeVisible()
    await expect(dialog.getByText('审查流程')).toBeVisible()
    await dialog.getByRole('switch', { name: '禁用 review' }).click()
    await dialog.getByRole('button', { name: '关闭项目设置' }).click()

    const composer = page.getByPlaceholder(/输入问题/)
    await composer.fill('/')
    await expect(page.locator('.command-menu').getByText('/review [范围]')).toHaveCount(0)

    await page.getByRole('button', { name: '项目设置' }).click()
    dialog = page.getByRole('dialog', { name: '项目设置' })
    await dialog.getByRole('switch', { name: '启用 review' }).click()
    await dialog.getByRole('button', { name: '关闭项目设置' }).click()
    await composer.fill('/')
    await expect(page.locator('.command-menu').getByText('/review [范围]')).toBeVisible()

    const automaticConversationResponse = await page.request.post(
      `/api/projects/${project.id}/conversations`,
      {
        headers,
        data: {
          title: '自动 Skill 验收',
          chat_profile_id: profileId,
          thinking_effort: 'medium',
        },
      },
    )
    expect(automaticConversationResponse.status()).toBe(201)
    const automaticConversation = await automaticConversationResponse.json()
    await page.goto(`/projects/${project.id}/chat/${automaticConversation.id}`)

    const automaticSubmitted = page.waitForResponse((response) => (
      response.url().includes(`/api/conversations/${automaticConversation.id}/runs`)
      && response.request().method() === 'POST'
    ))
    await page.getByPlaceholder(/输入问题/).fill('AUTO_SKILL_E2E 请自动使用 review 检查 backend')
    await page.getByRole('button', { name: '发送' }).click()
    const automaticRun = (await (await automaticSubmitted).json()).run
    await expect.poll(async () => {
      const response = await page.request.get(`/api/runs/${automaticRun.id}`)
      const run = await response.json()
      return {
        active_skill: run.active_skill,
        status: run.status,
        error: run.error,
      }
    }).toMatchObject({
      active_skill: { name: 'review', invocation: 'model' },
      status: 'running',
      error: null,
    })

    await page.getByRole('button', { name: '查看上下文' }).click()
    const contextDialog = page.getByRole('dialog', { name: '上下文预算' })
    await contextDialog.getByText('详情', { exact: true }).click()
    await expect(contextDialog.locator('.context-budget-row').filter({ hasText: 'Skill 目录' }).locator('strong')).toHaveText('0')
    await expect(contextDialog.locator('.context-budget-row').filter({ hasText: '活动 Skill' }).locator('strong')).not.toHaveText('0')
    await page.getByRole('button', { name: '查看上下文' }).click()

    await expect(page.getByText('SKILL_E2E_OK')).toBeVisible({ timeout: 30_000 })
    const automaticDisclosure = page.locator('.run-disclosure').last()
    await automaticDisclosure.locator(':scope > summary').click()
    await expect(automaticDisclosure.getByText('Skill · review')).toBeVisible()
    await expect(automaticDisclosure.getByText('自动加载')).toBeVisible()

    const manualConversationResponse = await page.request.post(
      `/api/projects/${project.id}/conversations`,
      {
        headers,
        data: {
          title: '显式 Skill 验收',
          chat_profile_id: profileId,
          thinking_effort: 'medium',
        },
      },
    )
    expect(manualConversationResponse.status()).toBe(201)
    const manualConversation = await manualConversationResponse.json()
    await page.goto(`/projects/${project.id}/chat/${manualConversation.id}`)
    const manualComposer = page.getByPlaceholder(/输入问题/)
    await manualComposer.fill('/')
    await expect(page.locator('.command-menu').getByText('/review [范围]')).toBeVisible()
    const submitted = page.waitForRequest((request) => (
      request.url().includes(`/api/conversations/${manualConversation.id}/runs`)
      && request.method() === 'POST'
    ))
    await manualComposer.fill('/review MANUAL_SKILL_E2E backend')
    await page.getByRole('button', { name: '发送' }).click()
    const request = await submitted
    expect(request.postDataJSON()).toMatchObject({
      content: '/review MANUAL_SKILL_E2E backend',
      requested_skill: 'review',
      skill_arguments: 'MANUAL_SKILL_E2E backend',
    })
    await expect(page.getByText('SKILL_E2E_OK')).toBeVisible({ timeout: 30_000 })
    const manualDisclosure = page.locator('.run-disclosure').last()
    await manualDisclosure.locator(':scope > summary').click()
    await expect(manualDisclosure.getByText('Skill · review')).toBeVisible()
    await expect(manualDisclosure.getByText('显式加载')).toBeVisible()
  } finally {
    await disposeProject(page.request, csrfToken!, fixture)
    if (profileId) {
      const removed = await page.request.delete(`/api/model-profiles/${profileId}`, { headers })
      expect(removed.status()).toBe(204)
    }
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
    await expect(page.getByPlaceholder(/输入问题/)).toHaveCount(0)
  } finally {
    await disposeProject(page.request, csrfToken!, left)
    await disposeProject(page.request, csrfToken!, right)
  }
})
