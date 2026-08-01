import {mkdir, readFile, rename, writeFile} from 'node:fs/promises'
import {join} from 'node:path'
import {z} from 'zod'

const configSchema = z.object({
  serverUrl: z.url().default('http://127.0.0.1:8000/api'),
  projectId: z.string().optional(),
  conversationId: z.string().optional(),
  modelProfileId: z.string().optional(),
  thinkingEffort: z.enum(['off', 'low', 'medium', 'high', 'xhigh', 'max']).default('medium'),
  permissionMode: z.enum(['ask', 'auto', 'full_access']).default('ask'),
  agentMode: z.enum(['default', 'plan']).default('default'),
  theme: z.enum(['auto', 'light', 'dark']).default('auto'),
  toolDetails: z.boolean().default(false),
})

export type CliConfig = z.infer<typeof configSchema>
export type ThinkingEffort = CliConfig['thinkingEffort']
export type PermissionMode = CliConfig['permissionMode']
export type AgentMode = CliConfig['agentMode']

export class ConfigStore {
  readonly path: string

  constructor(private readonly directory: string) {
    this.path = join(directory, 'config.json')
  }

  async read(): Promise<CliConfig> {
    try {
      return configSchema.parse(JSON.parse(await readFile(this.path, 'utf8')))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return configSchema.parse({})
      if (error instanceof SyntaxError || error instanceof z.ZodError) {
        throw new Error(`CLI 配置无效：${this.path}`, {cause: error})
      }
      throw error
    }
  }

  async write(config: CliConfig): Promise<void> {
    const value = configSchema.parse(config)
    await mkdir(this.directory, {recursive: true})
    const temporary = `${this.path}.${process.pid}.tmp`
    await writeFile(temporary, `${JSON.stringify(value, null, 2)}\n`, {encoding: 'utf8', mode: 0o600})
    await rename(temporary, this.path)
  }
}
