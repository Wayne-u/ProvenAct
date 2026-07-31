#!/usr/bin/env node

import {Command} from 'commander'

import {registerSystemCommands} from './commands/system.js'
import {ApiContractError, ApiError, ApiNetworkError} from './core/api.js'
import {createRuntime} from './core/runtime.js'
import {ProtocolError} from './core/server.js'
import {launchInteractive} from './ui/launch.js'

const program = new Command()
  .name('my-rag')
  .description('Local RAG 的终端 Agent 与管理客户端')
  .version('0.2.0')
  .showHelpAfterError()

registerSystemCommands(program, createRuntime)
program.action(async () => launchInteractive(await createRuntime()))

program.parseAsync().catch((error: unknown) => {
  if (error instanceof ApiError) {
    const request = error.requestId ? ` · request ${error.requestId}` : ''
    console.error(`错误：${error.message}${request}`)
    process.exitCode = error.status === 401 || error.status === 403 ? 3 : 5
    return
  }
  if (error instanceof ProtocolError || error instanceof ApiContractError) {
    console.error(`错误：${error.message}`)
    process.exitCode = 3
    return
  }
  if (error instanceof ApiNetworkError) {
    console.error(`错误：${error.message}`)
    process.exitCode = 4
    return
  }
  console.error(`错误：${(error as Error).message}`)
  process.exitCode = 1
})
