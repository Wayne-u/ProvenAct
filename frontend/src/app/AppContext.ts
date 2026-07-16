import { createContext, useContext } from 'react'
import type { AuthUser } from '../features/auth/AuthScreens'
import type { Conversation, Health, KnowledgeBase, ModelProfile, Project } from '../shared/types'

export type KnowledgeBasesLoadState =
  | { status: 'loading' }
  | { status: 'ready' }
  | { status: 'error'; message: string }

export interface AppState {
  knowledgeBases: KnowledgeBase[]
  knowledgeBasesLoadState: KnowledgeBasesLoadState
  refreshKnowledgeBases: () => Promise<void>
  projects: Project[]
  refreshProjects: () => Promise<void>
  upsertProject: (project: Project) => void
  conversations: Conversation[]
  refreshConversations: () => Promise<void>
  upsertConversation: (conversation: Conversation) => void
  removeConversation: (conversationId: string) => void
  modelProfiles: ModelProfile[]
  refreshModelProfiles: (force?: boolean) => Promise<void>
  health: Health | null
  user: AuthUser
  logout: () => Promise<void>
}

export const AppContext = createContext<AppState | null>(null)

export function useApp() {
  const context = useContext(AppContext)
  if (!context) throw new Error('AppContext missing')
  return context
}
