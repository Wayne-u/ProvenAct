import {ensureAuthenticated} from './auth.js'
import type {CliRuntime} from './runtime.js'

export async function ensureReady(runtime: CliRuntime): Promise<void> {
  await runtime.backend.ensure()
  await ensureAuthenticated(runtime.api)
}
