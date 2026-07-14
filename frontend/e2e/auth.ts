import { expect, test } from '@playwright/test'

const sessionToken = process.env.E2E_SESSION_TOKEN
export const csrfToken = process.env.E2E_CSRF_TOKEN
const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'

test.beforeEach(async ({ context }) => {
  test.skip(!sessionToken || !csrfToken, 'Authenticated RAG checks require test session tokens')
  await context.addCookies([
    { name: 'rag_session', value: sessionToken!, url: baseURL, httpOnly: true, sameSite: 'Strict' },
    { name: 'rag_csrf', value: csrfToken!, url: baseURL, sameSite: 'Strict' },
  ])
})

export { expect, test }
