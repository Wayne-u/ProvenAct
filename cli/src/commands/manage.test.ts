import {Command} from 'commander'
import {describe, expect, it, vi} from 'vitest'

import type {CliRuntime} from '../core/runtime.js'
import {registerManagementCommands} from './manage.js'

function program(factory: () => Promise<CliRuntime>): Command {
  const command = new Command().exitOverride()
  registerManagementCommands(command, factory)
  return command
}

describe('management commands', () => {
  it('blocks permanent deletion before creating a runtime unless --yes is explicit', async () => {
    const factory = vi.fn<() => Promise<CliRuntime>>()

    await expect(program(factory).parseAsync(['node', 'test', 'project', 'delete', 'project-1']))
      .rejects.toThrow('必须显式传入 --yes')
    expect(factory).not.toHaveBeenCalled()
  })

  it('writes validated local presentation settings without starting the backend', async () => {
    const write = vi.fn(async () => undefined)
    const runtime = {
      config: {
        serverUrl: 'http://127.0.0.1:8000/api', thinkingEffort: 'medium', permissionMode: 'ask',
        agentMode: 'default', theme: 'auto', toolDetails: false,
      },
      configs: {write},
    } as unknown as CliRuntime
    const stdout = vi.spyOn(process.stdout, 'write').mockImplementation(() => true)

    await program(async () => runtime).parseAsync(['node', 'test', 'config', 'set', 'theme', 'light'])

    expect(write).toHaveBeenCalledWith(expect.objectContaining({theme: 'light'}))
    expect(stdout).toHaveBeenCalled()
    stdout.mockRestore()
  })
})
