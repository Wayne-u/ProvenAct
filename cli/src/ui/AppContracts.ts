import type {AgentMode, PermissionMode, ThinkingEffort} from '../core/config.js'
import type {SkillSummary} from '../core/schemas.js'
import type {
  ApprovalDecision, ContextBudget, Message, RevertCheckpoint, RunEvent, RunReference, RuntimeTask,
  RuntimeTaskOutput, ToolApproval,
} from '../domain/chat.js'
import type {
  CollectionAction, CollectionData, CollectionKind, ManagerAction, ManagerData, ManagerKind,
} from '../domain/management.js'
import type {NavigationSnapshot} from '../domain/navigation.js'
import type {ResourceItem} from '../domain/resources.js'
import type {FollowUp, FollowUpInput} from '../domain/followUps.js'
import type {StreamState} from '../domain/runSession.js'
import type {PreferenceContext, PreferenceKind} from './preferences.js'
import type {ThemeMode} from './theme.js'

export interface AppContext {
  navigation: NavigationSnapshot
  messages: Message[]
  events?: Record<string, RunEvent[]>
  activeRunId?: string
  notice?: string
  resources?: ResourceItem[]
  skills?: SkillSummary[]
  gitBranch?: string
  contextPercent?: number
  contextBudget?: ContextBudget
  thinkingEffort?: ThinkingEffort
  permissionMode?: PermissionMode
  agentMode?: AgentMode
  followUps?: FollowUp[]
}

export interface PromptResult {
  context: AppContext
  userMessage: Message
  assistantMessage: Message
}

export interface ResumeResult {
  context: AppContext
  assistantMessage: Message
}

export type ApprovalResolution = ApprovalDecision | 'superseded'
export type ApprovalRequest = (approval: ToolApproval) => Promise<ApprovalResolution>
export type StreamUpdate = (state: StreamState) => void
export type RollbackMode = 'code' | 'context' | 'both'

export interface FollowUpActions {
  list: () => Promise<FollowUp[]>
  enqueue: (input: FollowUpInput) => Promise<FollowUp>
  beginEdit: (id: string) => Promise<FollowUp>
  update: (id: string, input: FollowUpInput) => Promise<FollowUp>
  cancelEdit: (id: string) => Promise<FollowUp>
  remove: (id: string) => Promise<void>
  steer: (id: string, runId: string, generationId: string) => Promise<FollowUp>
  refresh: () => Promise<AppContext>
}

export interface AppProps {
  initial: AppContext
  themeMode: ThemeMode
  toolDetails: boolean
  alternateScroll?: boolean
  mouseScroll?: boolean
  onScrollMode?: (mode: 'off' | 'alternate' | 'mouse') => void
  onProject: (id: string) => Promise<AppContext>
  onConversation: (id: string) => Promise<AppContext>
  onProfile: (id: string) => Promise<AppContext>
  onNewConversation?: (title?: string) => Promise<AppContext>
  onHome?: () => Promise<AppContext>
  onPreference?: (kind: PreferenceKind, value: string) => Promise<PreferenceContext>
  onRename?: (title: string) => Promise<AppContext>
  onClear?: () => Promise<AppContext>
  onCompact?: () => Promise<AppContext>
  onFork?: (runId: string) => Promise<AppContext>
  onRollback?: (runId: string, mode: RollbackMode) => Promise<AppContext>
  onOpenRevert?: () => Promise<RevertCheckpoint[]>
  onOpenManager?: (kind: ManagerKind) => Promise<{data: ManagerData; context: AppContext}>
  onManageAction?: (action: ManagerAction, kind: ManagerKind) => Promise<{data: ManagerData; context: AppContext}>
  onOpenCollection?: (kind: CollectionKind) => Promise<{data: CollectionData; context: AppContext}>
  onCollectionAction?: (action: CollectionAction) => Promise<{data: CollectionData; context: AppContext}>
  onTasks?: () => Promise<RuntimeTask[]>
  onTaskOutput?: (taskId: string, before?: number) => Promise<RuntimeTaskOutput>
  onToolOutput?: (executionId: string) => Promise<string>
  onStopTask?: (taskId: string) => Promise<RuntimeTask>
  followUpActions?: FollowUpActions
  onPrompt?: (
    value: string,
    files: string[],
    references: RunReference[],
    onUpdate: StreamUpdate,
    onApproval: ApprovalRequest,
    requestedSkill?: string,
  ) => Promise<PromptResult>
  onShell?: (command: string, onUpdate: StreamUpdate) => Promise<PromptResult>
  onResume?: (runId: string, onUpdate: StreamUpdate, onApproval: ApprovalRequest) => Promise<ResumeResult>
  onCancel?: (runId: string) => Promise<void>
}
