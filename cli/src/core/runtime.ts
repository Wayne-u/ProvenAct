import {ApiClient} from './api.js'
import {ConfigStore} from './config.js'
import {KeyringSessionStore} from './credentials.js'
import {repositoryOriginToken, resolveRuntimePaths} from './paths.js'
import {BackendManager} from './server.js'

export async function createRuntime() {
  const paths = resolveRuntimePaths()
  const configs = new ConfigStore(paths.configDirectory)
  const config = await configs.read()
  const serverUrl = process.env.PROVENACT_SERVER_URL ?? config.serverUrl
  const sessions = new KeyringSessionStore(paths.python, paths.bridge, serverUrl)
  const originToken = process.env.PROVENACT_ORIGIN_TOKEN
    ?? repositoryOriginToken(paths.repository)
  const api = new ApiClient(serverUrl, sessions, originToken)
  return {
    paths,
    configs,
    config,
    sessions,
    api,
    backend: new BackendManager(api, paths),
  }
}

export type CliRuntime = Awaited<ReturnType<typeof createRuntime>>
