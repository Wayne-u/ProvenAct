import { defineConfig } from '@playwright/test'

const apiPort = process.env.E2E_API_PORT || '8000'
const frontendPort = process.env.E2E_FRONTEND_PORT || '5173'
const skillModelPort = process.env.E2E_SKILL_MODEL_PORT || '18080'

export default defineConfig({
  testDir: './e2e',
  use: { baseURL: process.env.E2E_BASE_URL || `http://127.0.0.1:${frontendPort}` },
  webServer: [
    {
      command: `..\\.venv\\Scripts\\python.exe ..\\scripts\\fake_skill_model.py --port ${skillModelPort}`,
      url: `http://127.0.0.1:${skillModelPort}/health`,
      reuseExistingServer: false,
    },
    {
      command: `..\\.venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port ${apiPort}`,
      cwd: '../backend',
      url: `http://127.0.0.1:${apiPort}/api/health`,
      reuseExistingServer: false,
    },
    {
      command: `npm run dev -- --host 127.0.0.1 --port ${frontendPort}`,
      url: `http://127.0.0.1:${frontendPort}`,
      reuseExistingServer: false,
    },
  ],
})
