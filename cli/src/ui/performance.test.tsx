import {render} from 'ink-testing-library'
import {expect, it} from 'vitest'

import type {Message} from '../domain/chat.js'
import {App} from './App.js'
import {navigation, preferenceContext, userMessage} from './testFixtures.js'
import type {PreferenceContext} from './preferences.js'

it('does not re-render the conversation timeline while typing commands', async () => {
  let attachmentReads = 0
  const measuredMessage = {...userMessage} as Message
  Object.defineProperty(measuredMessage, 'attachments', {
    enumerable: true,
    get() { attachmentReads += 1; return [] },
  })
  const context = {navigation, messages: [measuredMessage]}
  const instance = render(
    <App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPreference={async () => preferenceContext()} onPrompt={async () => { throw new Error('not called') }}
    />,
  )
  attachmentReads = 0

  instance.stdin.write('/')
  await new Promise((resolve) => setTimeout(resolve, 20))
  instance.stdin.write('\u001b[B')
  await new Promise((resolve) => setTimeout(resolve, 20))

  expect(instance.lastFrame()).toContain('/session')
  expect(attachmentReads).toBe(0)
})

it('shows a mode switch before persistence finishes', async () => {
  const context = {navigation, messages: [userMessage]}
  let finishPreference!: (context: PreferenceContext) => void
  const pending = new Promise<PreferenceContext>((resolve) => { finishPreference = resolve })
  const instance = render(
    <App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={async () => context} onProfile={async () => context}
      onPreference={() => pending} onPrompt={async () => { throw new Error('not called') }}
    />,
  )
  const lineCount = (instance.lastFrame() ?? '').split('\n').length

  instance.stdin.write('\u001b[Z')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).toContain('Plan ·')
  expect(instance.lastFrame()).not.toContain('正在处理')
  expect(instance.lastFrame()).not.toContain('Ctrl+P 选择项目')
  expect((instance.lastFrame() ?? '').split('\n')).toHaveLength(lineCount)
  instance.stdin.write('继续输入')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).toContain('继续输入')

  const planConversation = {...navigation.conversation!, agent_mode: 'plan' as const}
  finishPreference(preferenceContext({...navigation, conversation: planConversation}))
  await new Promise((resolve) => setTimeout(resolve, 20))
  expect(instance.lastFrame()).toContain('Plan ·')
})

it('closes the picker before a context switch finishes', async () => {
  const context = {navigation, messages: [userMessage]}
  let finishSwitch!: (context: typeof context) => void
  const pending = new Promise<typeof context>((resolve) => { finishSwitch = resolve })
  const instance = render(
    <App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={() => pending} onConversation={async () => context} onProfile={async () => context}
      onPrompt={async () => { throw new Error('not called') }}
    />,
  )

  instance.stdin.write('\x10')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).toContain('切换上下文')
  instance.stdin.write('\r')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).not.toContain('切换上下文')
  expect(instance.lastFrame()).toContain('正在切换项目…')

  finishSwitch(context)
  await new Promise((resolve) => setTimeout(resolve, 20))
  expect(instance.lastFrame()).not.toContain('正在切换项目…')
})

it('closes session management before switching a conversation finishes', async () => {
  const context = {navigation, messages: [userMessage]}
  const collection = {
    kind: 'conversation' as const,
    active: [{id: 'conversation-1', label: '修复测试', description: '当前对话', current: true}],
    archived: [],
  }
  const pending = new Promise<typeof context>(() => undefined)
  const instance = render(
    <App
      initial={context} themeMode="dark" toolDetails={false}
      onProject={async () => context} onConversation={() => pending} onProfile={async () => context}
      onOpenCollection={async () => ({data: collection, context})}
      onCollectionAction={async () => ({data: collection, context})}
      onPrompt={async () => { throw new Error('not called') }}
    />,
  )

  instance.stdin.write('/session')
  await new Promise((resolve) => setTimeout(resolve, 10))
  instance.stdin.write('\r')
  await new Promise((resolve) => setTimeout(resolve, 20))
  expect(instance.lastFrame()).toContain('会话管理')
  instance.stdin.write('\r')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).not.toContain('会话管理')
  expect(instance.lastFrame()).toContain('正在切换会话…')
})
