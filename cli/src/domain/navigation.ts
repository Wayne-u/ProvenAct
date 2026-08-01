import {z} from 'zod'

import type {ApiClient} from '../core/api.js'
import {
  conversationSchema,
  modelProfileSchema,
  projectSchema,
  type Conversation,
  type ModelProfile,
  type Project,
} from '../core/schemas.js'

export interface NavigationSnapshot {
  projects: Project[]
  conversations: Conversation[]
  profiles: ModelProfile[]
  project: Project | undefined
  conversation: Conversation | undefined
  profile: ModelProfile | undefined
  workingDirectory?: string
}

export class NavigationClient {
  constructor(private readonly api: ApiClient) {}

  projects(): Promise<Project[]> {
    return this.api.request('/projects', z.array(projectSchema))
  }

  conversations(projectId: string): Promise<Conversation[]> {
    return this.api.request(
      `/conversations?project_id=${encodeURIComponent(projectId)}`,
      z.array(conversationSchema),
    )
  }

  profiles(): Promise<ModelProfile[]> {
    return this.api.request('/model-profiles', z.array(modelProfileSchema))
  }

  createProject(rootPath: string, name: string): Promise<Project> {
    return this.api.request('/projects', projectSchema, {
      method: 'POST',
      body: JSON.stringify({root_path: rootPath, name}),
    })
  }

  updateConversation(conversationId: string, changes: Partial<Pick<
    Conversation,
    'title' | 'chat_profile_id' | 'thinking_enabled' | 'thinking_effort' | 'permission_mode' | 'agent_mode'
  >>): Promise<Conversation> {
    return this.api.request(`/conversations/${conversationId}`, conversationSchema, {
      method: 'PATCH',
      body: JSON.stringify(changes),
    })
  }
}
