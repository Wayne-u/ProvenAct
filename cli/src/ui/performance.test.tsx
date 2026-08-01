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

  instance.stdin.write('\u001b[Z')
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(instance.lastFrame()).toContain('Plan ·')

  const planConversation = {...navigation.conversation!, agent_mode: 'plan' as const}
  finishPreference(preferenceContext({...navigation, conversation: planConversation}))
  await new Promise((resolve) => setTimeout(resolve, 20))
  expect(instance.lastFrame()).toContain('Plan ·')
})
