import {z} from 'zod'

import type {ApiClient} from '../core/api.js'
import {
  conversationSchema, knowledgeBaseSchema, projectSchema, skillSummarySchema,
  type Conversation, type KnowledgeBase, type Project, type SkillSummary,
} from '../core/schemas.js'

export type ManagerKind = 'skills' | 'knowledge'

export type CollectionKind = 'project' | 'conversation'

export interface CollectionItem {
  id: string
  label: string
  description: string
  current: boolean
}

export interface CollectionData {
  kind: CollectionKind
  active: CollectionItem[]
  archived: CollectionItem[]
}

export type CollectionAction = {
  kind: 'archive' | 'restore' | 'delete'
  entity: CollectionKind
  id: string
}

export interface ManagerData {
  kind: ManagerKind
  project: Project | undefined
  conversation: Conversation | undefined
  skills: SkillSummary[]
  knowledgeBases: KnowledgeBase[]
  archivedProjects: Project[]
  archivedConversations: Conversation[]
}

export type ManagerAction =
  | {kind: 'toggle-skill'; name: string; enabled: boolean; sha256: string}
  | {kind: 'delete-skill'; name: string; sha256: string}
  | {kind: 'toggle-knowledge'; id: string}

export class ManagementClient {
  constructor(private readonly api: ApiClient) {}

  projects(archived = false): Promise<Project[]> {
    return this.api.request(`/projects?archived=${archived}`, z.array(projectSchema))
  }

  conversations(projectId: string, archived = false): Promise<Conversation[]> {
    return this.api.request(
      `/conversations?project_id=${encodeURIComponent(projectId)}&archived=${archived}`,
      z.array(conversationSchema),
    )
  }

  knowledgeBases(): Promise<KnowledgeBase[]> {
    return this.api.request('/knowledge-bases', z.array(knowledgeBaseSchema))
  }

  archiveProject(id: string): Promise<Project> {
    return this.api.request(`/projects/${id}/archive`, projectSchema, {method: 'POST'})
  }

  restoreProject(id: string): Promise<Project> {
    return this.api.request(`/projects/${id}/restore`, projectSchema, {method: 'POST'})
  }

  deleteProject(id: string): Promise<void> {
    return this.api.request(`/projects/${id}`, z.undefined(), {method: 'DELETE'})
  }

  archiveConversation(id: string): Promise<Conversation> {
    return this.api.request(`/conversations/${id}/archive`, conversationSchema, {method: 'POST'})
  }

  restoreConversation(id: string): Promise<Conversation> {
    return this.api.request(`/conversations/${id}/restore`, conversationSchema, {method: 'POST'})
  }

  deleteConversation(id: string): Promise<void> {
    return this.api.request(`/conversations/${id}`, z.undefined(), {method: 'DELETE'})
  }

  setSkill(projectId: string, name: string, enabled: boolean, sha256: string): Promise<SkillSummary> {
    return this.api.request(`/projects/${projectId}/skills/${encodeURIComponent(name)}`, skillSummarySchema, {
      method: 'PUT', body: JSON.stringify({enabled, expected_sha256: sha256}),
    })
  }

  deleteSkill(projectId: string, name: string, sha256: string): Promise<void> {
    return this.api.request(
      `/projects/${projectId}/skills/${encodeURIComponent(name)}?expected_sha256=${encodeURIComponent(sha256)}`,
      z.undefined(), {method: 'DELETE'},
    )
  }

  setKnowledgeBases(projectId: string, ids: string[]): Promise<Project> {
    return this.api.request(`/projects/${projectId}/knowledge-bases`, projectSchema, {
      method: 'PUT', body: JSON.stringify({knowledge_base_ids: ids}),
    })
  }
}
