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
}
