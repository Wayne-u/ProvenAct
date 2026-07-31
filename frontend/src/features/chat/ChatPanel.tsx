import { ArrowDown, ArrowRight, Bot, X } from 'lucide-react'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ConfirmDialog } from '../../shared/Dialog'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { api, createRun, getRun, getRunEvents, streamRun } from '../../shared/api'
import type {
  Conversation,
  ConversationRun,
  ContextCompact,
  DocumentFolder,
  KnowledgeBase,
  Message,
  ModelProfile,
  Project,
  PermissionMode, AgentMode,
  RunEvent,
  RunReference, RollbackResult,
  SkillSummary,
} from '../../shared/types'
import { ApprovalPopover } from './ApprovalPopover'
import { approvalActions } from './approvalActions'
import { ChatComposer } from './ChatComposer'
import type { ThinkingEffort } from './ComposerModelPanel'
import { isActiveRunStatus, loadConversationHistory } from './conversationHistory'
import { ContextPanel } from './ContextPanel'
import { MessageCard } from './MessageCard'
import { mergeRunEvent } from './assistantStream'
import { parseSlashCommand, projectCommands } from './commands'
import {
  draftReferences,
  insertMention,
  reconcileMentionTokens,
  stripStructuredMentions,
  type MentionOption, type MentionToken,
} from './mentions'
import { useChatScroll } from './useChatScroll'
import { useChatAction } from './useChatAction'
import { useAgentMode } from './useAgentMode'
import { useMentionOptions } from './useMentionOptions'
import { useDraftAttachments } from './useDraftAttachments'
const disabledProfileMessage = '当前会话使用的模型已被禁用，请重新选择模型。'
export function ChatPanel({ project, knowledgeBases, conversationId, conversations, profiles, skills, refreshConversations, upsertConversation }: {
  project: Project
  knowledgeBases: KnowledgeBase[]
  conversationId?: string
  conversations: Conversation[]
  profiles: ModelProfile[]
  skills: SkillSummary[]
  refreshConversations: () => Promise<void>
  upsertConversation: (conversation: Conversation) => void
}) {
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [runs, setRuns] = useState<Record<string, ConversationRun>>({})
  const [events, setEvents] = useState<Record<string, RunEvent[]>>({})
  const [input, setInput] = useState('')
  const [mentionTokens, setMentionTokens] = useState<MentionToken[]>([])
  const [profileId, setProfileId] = useState('')
  const [thinking, setThinking] = useState<ThinkingEffort>('off')
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('auto')
  const [selectedSkill, setSelectedSkill] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyFailed, setHistoryFailed] = useState(false)
  const [commandFeedback, setCommandFeedback] = useState('')
  const [newConversationTitle, setNewConversationTitle] = useState('新对话')
  const [confirmClear, setConfirmClear] = useState(false)
  const [clearError, setClearError] = useState('')
  const [contextOpen, setContextOpen] = useState(false)
  const [contextRefreshVersion, setContextRefreshVersion] = useState(0)
  const requestSequence = useRef(0)
  const submitLock = useRef(false)
  const eventCursor = useRef<Record<string, number>>({})
  const loadedRunEvents = useRef(new Set<string>())
  const refreshedTerminalRuns = useRef(new Set<string>())
  const refreshingTerminalRuns = useRef(new Map<string, Promise<void>>())
  const {
    viewport: chatViewport,
    content: chatContent,
    showJump: showJumpToLatest,
    pinLatest,
    jumpToLatest,
    followContent,
    handleScroll,
  } = useChatScroll()
  const navigate = useNavigate()
  const { attachments, addFiles, removeAttachment, clearAttachments } = useDraftAttachments()
  const { options: mentionOptions, error: mentionError } = useMentionOptions(project, knowledgeBases, folders, input)
  const { busy: actionBusy, isBusy: isActionBusy, run: performChatAction } = useChatAction((key, message) => {
    setCommandFeedback(message)
    if (key === 'clear') setClearError(message)
  }, () => setCommandFeedback(''))
  const { decideApproval, resetToolGrants } = approvalActions(conversation?.id, setRuns, performChatAction)
  const loadMessages = useCallback(async (conversationId: string) => {
    const request = ++requestSequence.current
    const snapshot = await loadConversationHistory(conversationId)
    if (request !== requestSequence.current) return
    snapshot.activeEvents.forEach((item) => {
      eventCursor.current[item.run.id] = Math.max(0, ...item.events.map((event) => event.id))
      loadedRunEvents.current.add(item.run.id)
    })
    setMessages(snapshot.messages)
    setRuns((current) => ({ ...current, ...Object.fromEntries(snapshot.runs.map((run) => [run.id, run])) }))
    setEvents((current) => ({ ...current, ...Object.fromEntries(snapshot.activeEvents.map((item) => [item.run.id, item.events])) }))
  }, [])
  const indexedConversation = conversationId ? conversations.find((item) => item.id === conversationId) : undefined
  const indexedConversationId = indexedConversation?.id
  useEffect(() => {
    let active = true
    setFolders([])
    void Promise.all(project.knowledge_bases.map(({ id }) => (
      api<DocumentFolder[]>(`/knowledge-bases/${id}/folders`)
    ))).then((folderGroups) => {
      if (!active) return
      setFolders(folderGroups.flat())
    }).catch((reason) => {
      if (active) setCommandFeedback(`加载知识库范围失败：${(reason as Error).message}`)
    })
    return () => { active = false }
  }, [project.knowledge_bases])
  useEffect(() => {
    requestSequence.current += 1
    eventCursor.current = {}
    loadedRunEvents.current.clear()
    refreshedTerminalRuns.current.clear()
    refreshingTerminalRuns.current.clear()
    setMessages([]); setRuns({}); setEvents({}); setInput(''); setMentionTokens([]); setSelectedSkill(null); clearAttachments(); setHistoryLoading(false); setHistoryFailed(false)
    if (!indexedConversationId) { setConversation(null); return }
    pinLatest()
    let active = true
    setHistoryLoading(true)
    void loadMessages(indexedConversationId)
      .then(() => { if (active) setHistoryFailed(false) })
      .catch((reason) => { if (active) { setHistoryFailed(true); setCommandFeedback(`加载对话失败：${(reason as Error).message}`) } })
      .finally(() => { if (active) setHistoryLoading(false) })
    return () => { active = false; requestSequence.current += 1 }
  }, [clearAttachments, indexedConversationId, loadMessages, pinLatest, project.id])
  const retryHistory = async () => {
    if (!indexedConversationId || historyLoading) return
    setHistoryLoading(true)
    setHistoryFailed(false)
    setCommandFeedback('')
    try {
      await loadMessages(indexedConversationId)
    } catch (reason) {
      setHistoryFailed(true)
      setCommandFeedback(`加载对话失败：${(reason as Error).message}`)
    } finally {
      setHistoryLoading(false)
    }
  }
  useEffect(() => {
    if (indexedConversation) {
      setConversation(indexedConversation)
      const savedProfile = profiles.find((item) => item.id === indexedConversation.chat_profile_id)
      setProfileId(savedProfile?.id || '')
      setCommandFeedback((current) => indexedConversation.chat_profile_id && !savedProfile
        ? disabledProfileMessage
        : current === disabledProfileMessage ? '' : current)
      setThinking(indexedConversation.thinking_enabled ? indexedConversation.thinking_effort : 'off')
      setPermissionMode(indexedConversation.permission_mode)
      return
    }
    if (!conversationId) {
      setProfileId(profiles.find((item) => item.is_default)?.id || profiles[0]?.id || '')
      setThinking('off')
      setPermissionMode('auto')
    }
  }, [conversationId, indexedConversation, profiles])
  useEffect(() => {
    if (mentionError) setCommandFeedback(`浏览项目目录失败：${mentionError}`)
  }, [mentionError])
  useEffect(() => { followContent() }, [events, followContent, messages])
  const runByMessage = useMemo(() => Object.fromEntries(Object.values(runs).flatMap((run) => [[run.user_message_id, run], [run.assistant_message_id, run]])), [runs])
  const commandOptions = useMemo(() => projectCommands(skills), [skills])
  const activeRun = Object.values(runs).find((run) => run.conversation_id === conversation?.id && isActiveRunStatus(run.status))
  const activeRunId = activeRun?.id
  useEffect(() => {
    if (!activeRunId) return
    const controller = new AbortController()
    let lastId = eventCursor.current[activeRunId] || 0
    let snapshotTimer: number | undefined
    const applyRunSnapshot = async (run: ConversationRun) => {
      if (controller.signal.aborted) return
      if (!isActiveRunStatus(run.status) && !refreshedTerminalRuns.current.has(run.id)) {
        let refresh = refreshingTerminalRuns.current.get(run.id)
        if (!refresh) {
          refresh = Promise.all([
            loadMessages(run.conversation_id),
            refreshConversations(),
          ]).then(() => {
            if (controller.signal.aborted) return
            refreshedTerminalRuns.current.add(run.id)
            setContextRefreshVersion((value) => value + 1)
          })
          refreshingTerminalRuns.current.set(run.id, refresh)
        }
        try {
          await refresh
          return
        } finally {
          if (refreshingTerminalRuns.current.get(run.id) === refresh) refreshingTerminalRuns.current.delete(run.id)
        }
      }
      setRuns((current) => ({ ...current, [run.id]: run }))
    }
    const updateEvent = (event: RunEvent) => {
      if (event.id <= lastId) return
      lastId = Math.max(lastId, event.id)
      eventCursor.current[activeRunId] = lastId
      setEvents((current) => mergeRunEvent(current, activeRunId, event))
      if (event.event_type === 'context_compaction' || event.event_type === 'context_compaction_finished') {
        setContextRefreshVersion((value) => value + 1)
      }
      if (event.event_type === 'context_compaction_started' || event.event_type === 'context_compaction_finished' || event.event_type === 'context_compaction') {
        setRuns((current) => {
          const run = current[activeRunId]
          if (!run) return current
          return {
            ...current,
            [activeRunId]: {
              ...run,
              current_activity: event.event_type === 'context_compaction_started'
                ? '正在压缩上下文'
                : '模型正在判断是否需要工具',
            },
          }
        })
      }
      if (event.event_type.startsWith('tool_')) {
        if (event.event_type === 'tool_started') {
          setRuns((current) => {
            const run = current[activeRunId]
            if (!run) return current
            return {
              ...current,
              [activeRunId]: {
                ...run,
                current_activity: `正在${event.title}`,
              },
            }
          })
        }
        if (event.event_type !== 'tool_finished') return
      }
      window.clearTimeout(snapshotTimer)
      snapshotTimer = window.setTimeout(() => {
        void getRun(activeRunId).then(applyRunSnapshot).catch((error) => {
          if (!controller.signal.aborted) setCommandFeedback(`刷新运行状态失败：${(error as Error).message}`)
        })
      }, 75)
    }
    const consume = async () => {
      while (!controller.signal.aborted) {
        let run: ConversationRun
        try {
          lastId = await streamRun(activeRunId, lastId, updateEvent, controller.signal)
        } catch (error) {
          if ((error as Error).name === 'AbortError' || controller.signal.aborted) return
          setCommandFeedback(`事件流正在重连：${(error as Error).message}`)
          await new Promise((resolve) => window.setTimeout(resolve, 600))
          continue
        }
        try {
          run = await getRun(activeRunId)
          if (controller.signal.aborted) return
          await applyRunSnapshot(run)
          if (!isActiveRunStatus(run.status)) return
        } catch (error) {
          if ((error as Error).name === 'AbortError' || controller.signal.aborted) return
          setCommandFeedback(`刷新运行结果失败：${(error as Error).message}`)
          await new Promise((resolve) => window.setTimeout(resolve, 600))
        }
      }
    }
    void consume()
    return () => { controller.abort(); window.clearTimeout(snapshotTimer) }
  }, [activeRunId, loadMessages, refreshConversations])
  const createConversation = async (title = newConversationTitle, agentMode: AgentMode) => {
    const created = await api<Conversation>(`/projects/${project.id}/conversations`, {
      method: 'POST',
      body: JSON.stringify({ title, chat_profile_id: profileId || null, thinking_enabled: thinking !== 'off', thinking_effort: thinking === 'off' ? 'medium' : thinking, permission_mode: permissionMode, agent_mode: agentMode }),
    })
    setConversation(created); upsertConversation(created); setNewConversationTitle('新对话')
    navigate(`/projects/${project.id}/chat/${created.id}`, { replace: true })
    return created
  }
  const patchConversation = async (changes: Partial<Pick<Conversation, 'title' | 'chat_profile_id' | 'thinking_enabled' | 'thinking_effort' | 'permission_mode' | 'agent_mode'>>) => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}`, { method: 'PATCH', body: JSON.stringify(changes) })
    setConversation(updated)
    upsertConversation(updated)
  }
  const { agentMode, changeAgentMode, planCompleted } = useAgentMode(
    conversation,
    runs,
    (mode) => performChatAction(
      'agent-mode',
      '更新运行模式',
      () => patchConversation({ agent_mode: mode }),
    ),
  )
  const ensureConversation = () => conversation ? Promise.resolve(conversation) : createConversation(newConversationTitle, agentMode)
  const dropConversationRuns = (conversationId: string) => {
    const ids = Object.values(runs).filter((run) => run.conversation_id === conversationId).map((run) => run.id)
    ids.forEach((id) => { delete eventCursor.current[id]; loadedRunEvents.current.delete(id) })
    ids.forEach((id) => refreshedTerminalRuns.current.delete(id))
    ids.forEach((id) => refreshingTerminalRuns.current.delete(id))
    setRuns((current) => Object.fromEntries(Object.entries(current).filter(([, run]) => run.conversation_id !== conversationId)))
    setEvents((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !ids.includes(id))))
  }
  const startRun = async (content: string, references: RunReference[], requestedSkill = selectedSkill) => {
    if (submitLock.current) return
    if (!profileId) { setCommandFeedback('请先在模型设置中启用对话模型。'); return }
    if (!content.trim() && !attachments.length) { setCommandFeedback('请输入内容或添加附件。'); return }
    submitLock.current = true; pinLatest(); setSubmitting(true); setCommandFeedback('')
    const pendingId = `pending-${Date.now()}`; const draftInput = input; const draftTokens = mentionTokens
    setMessages((current) => [...current, { id: pendingId, role: 'user', content: content.trim(), citations: [], references: [], attachments: [], status: 'queued' }])
    setInput(''); setMentionTokens([])
    try {
      const target = await ensureConversation()
      const accepted = await createRun(target.id, {
        content: content.trim(),
        chat_profile_id: profileId,
        thinking_effort: thinking,
        permission_mode: permissionMode,
        agent_mode: agentMode,
        references,
        attachment_ordinals: attachments.map((item) => item.ordinal),
        ...(requestedSkill ? {
          requested_skill: requestedSkill,
          skill_arguments: content.trim(),
        } : {}),
      }, attachments.map((item) => ({ ordinal: item.ordinal, file: item.file })))
      setRuns((current) => ({ ...current, [accepted.run.id]: accepted.run }))
      setEvents((current) => ({ ...current, [accepted.run.id]: [] }))
      setContextRefreshVersion((value) => value + 1)
      refreshedTerminalRuns.current.delete(accepted.run.id)
      setSelectedSkill(null); clearAttachments()
      const refreshes = await Promise.allSettled([loadMessages(target.id), refreshConversations()])
      const refreshErrors = refreshes.flatMap((result) => (
        result.status === 'rejected'
          ? [result.reason instanceof Error ? result.reason.message : String(result.reason)]
          : []
      ))
      const notices = [
        ...(accepted.warnings || []),
        ...(refreshErrors.length ? [`运行已创建，但界面刷新失败：${refreshErrors.join('；')}`] : []),
      ]
      if (notices.length) setCommandFeedback(notices.join('\n\n'))
    } catch (error) {
      setMessages((current) => current.filter((message) => message.id !== pendingId)); setInput(draftInput); setMentionTokens(draftTokens)
      setCommandFeedback(`创建运行失败：${(error as Error).message}`)
    } finally {
      submitLock.current = false
      setSubmitting(false)
    }
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const references = draftReferences({ text: input, tokens: mentionTokens })
    const value = stripStructuredMentions({ text: input, tokens: mentionTokens })
    if ((!value && !attachments.length) || submitting || activeRun || isActionBusy()) return
    if (attachments.length || selectedSkill) { await startRun(value, references); return }
    const slash = parseSlashCommand(value)
    if (!slash) { await startRun(value, references); return }
    try {
      const skillCommand = commandOptions.find((command) => command.name === slash.name && command.skill)
      if (skillCommand?.skill) {
        setSelectedSkill(skillCommand.skill); setInput(slash.argument)
        if (slash.argument) await startRun(slash.argument, references, skillCommand.skill)
        return
      }
      if (slash.name === '/clear') { setClearError(''); setConfirmClear(true); return }
      if (slash.name === '/new') {
        setInput(''); setMentionTokens([]); setNewConversationTitle(slash.argument || '新对话')
        setConversation(null); setMessages([]); setRuns({}); setEvents({})
        navigate(`/projects/${project.id}/chat`); return
      }
      if (slash.name === '/rename') {
        if (!conversation || !slash.argument) throw new Error('用法：/rename <名称>')
        setInput(''); setMentionTokens([])
        await performChatAction('rename', '重命名会话', () => patchConversation({ title: slash.argument })); return
      }
      if (slash.name === '/model') { setCommandFeedback('请在输入框下方选择模型。'); return }
      if (slash.name === '/thinking') {
        const level = slash.argument as ThinkingEffort
        if (!['off', 'low', 'medium', 'high', 'xhigh', 'max'].includes(level)) throw new Error('用法：/thinking <off|low|medium|high|xhigh|max>')
        setInput(''); setMentionTokens([]); setThinking(level)
        const updated = await performChatAction('thinking', '更新 Thinking', () => patchConversation({ thinking_enabled: level !== 'off', ...(level === 'off' ? {} : { thinking_effort: level }) }))
        if (!updated) setThinking(conversation?.thinking_enabled ? conversation.thinking_effort : 'off')
        return
      }
      if (slash.name === '/context') { setInput(''); setMentionTokens([]); setContextOpen(true); return }
      if (slash.name === '/compact') {
        if (!conversation) throw new Error('当前没有可压缩的会话')
        setInput(''); setMentionTokens([])
        let result: ContextCompact | undefined
        const succeeded = await performChatAction('compact', '压缩上下文', async () => {
          result = await api<ContextCompact>(`/conversations/${conversation.id}/compact`, { method: 'POST' })
        })
        if (succeeded && result) {
          setContextRefreshVersion((value) => value + 1)
          const before = Math.round(result.before_ratio * 100)
          const after = Math.round(result.after_ratio * 100)
          setCommandFeedback(result.status === 'compacted' ? `上下文已压缩至第 ${result.generation} 代（${before}% → ${after}%）。` : '当前没有可压缩的已完成上下文。')
        }
        return
      }
      if (slash.name === '/help') { setCommandFeedback(commandOptions.map((item) => `- \`${item.usage}\` — ${item.description}`).join('\n')); return }
      setCommandFeedback(`未知命令：\`${slash.name}\`。输入 \`/help\` 查看可用命令。`)
    } catch (error) {
      setCommandFeedback((error as Error).message)
    }
  }
  const clearConversation = async () => {
    if (!conversation) return
    setClearError('')
    const cleared = await performChatAction('clear', '清空会话', async () => {
      await api(`/conversations/${conversation.id}/messages`, { method: 'DELETE' })
      dropConversationRuns(conversation.id); setMessages([]); setConfirmClear(false)
      setContextRefreshVersion((value) => value + 1)
    })
    if (!cleared) return
    try {
      await refreshConversations()
    } catch (error) {
      setCommandFeedback(`会话已清空，但侧栏刷新失败：${(error as Error).message}`)
    }
  }
  const cancelRun = async (run: ConversationRun) => {
    await performChatAction(`cancel:${run.id}`, '取消运行', async () => {
      const updated = await api<ConversationRun>(`/runs/${run.id}/cancel`, { method: 'POST' })
      setRuns((current) => ({ ...current, [updated.id]: updated }))
    })
  }
  const restartRun = async (run: ConversationRun) => {
    let restarted: ConversationRun | null = null
    const succeeded = await performChatAction(`restart:${run.id}`, '重新运行', async () => {
      restarted = await api<ConversationRun>(`/runs/${run.id}/restart`, { method: 'POST' })
      setRuns((current) => ({ ...current, [restarted!.id]: restarted! }))
      setEvents((current) => ({ ...current, [restarted!.id]: [] }))
      eventCursor.current[restarted!.id] = 0
      loadedRunEvents.current.delete(restarted!.id)
      refreshedTerminalRuns.current.delete(restarted!.id)
    })
    if (!succeeded || !restarted) return
    try {
      await loadMessages(run.conversation_id)
    } catch (error) {
      setCommandFeedback(`运行已重新开始，但消息刷新失败：${(error as Error).message}`)
    }
  }
  const loadRunEvents = async (runId: string) => {
    if (loadedRunEvents.current.has(runId)) return
    loadedRunEvents.current.add(runId)
    try {
      const items = await getRunEvents(runId)
      eventCursor.current[runId] = Math.max(0, ...items.map((event) => event.id))
      setEvents((current) => ({ ...current, [runId]: items }))
    } catch (error) {
      loadedRunEvents.current.delete(runId)
      setCommandFeedback(`加载运行轨迹失败：${(error as Error).message}`)
    }
  }
  const changeProfile = async (value: string) => {
    if (isActionBusy()) return
    const previous = profileId
    setProfileId(value)
    if (!conversation) return
    const updated = await performChatAction('profile', '更新模型', () => patchConversation({ chat_profile_id: value }))
    if (!updated) setProfileId(previous)
  }
  const revertRun = async (run: ConversationRun) => {
    await performChatAction(`revert:${run.id}`, '回退源码改动', async () => {
      const reverted = await api<ConversationRun>(`/runs/${run.id}/workspace-revert`, { method: 'POST' })
      setRuns((current) => ({ ...current, [reverted.id]: reverted }))
      setCommandFeedback('本次运行的源码改动已回退；构建目录和二进制产物保持不变。')
      loadedRunEvents.current.delete(run.id)
      await loadRunEvents(run.id)
    })
  }
  const rollbackRun = async (run: ConversationRun, mode: 'code' | 'context' | 'both') => {
    await performChatAction(`rollback:${run.id}`, '回滚', async () => {
      const result = await api<RollbackResult>(`/runs/${run.id}/rollback`, { method: 'POST', body: JSON.stringify({ mode }) })
      await loadMessages(run.conversation_id)
      setContextRefreshVersion((value) => value + 1)
      setCommandFeedback(`已回滚${mode === 'code' ? '代码' : mode === 'context' ? '会话与上下文' : '代码、会话与上下文'}。${result.context_workspace_consistent ? '' : ' 当前代码与该检查点不一致。'}`)
    })
  }
  const forkRun = async (run: ConversationRun) => {
    await performChatAction(`fork:${run.id}`, 'Fork 会话', async () => {
      const result = await api<{ conversation: Conversation; workspace_consistent: boolean }>(`/runs/${run.id}/fork`, { method: 'POST' })
      upsertConversation(result.conversation)
      await refreshConversations()
      navigate(`/projects/${project.id}/chat/${result.conversation.id}`)
      if (!result.workspace_consistent) setCommandFeedback('Fork 已创建；当前代码与来源检查点不同，历史代码验证已标记过期。')
    })
  }
  const changeThinking = async (value: ThinkingEffort) => {
    if (isActionBusy()) return
    const previous = thinking
    setThinking(value)
    if (!conversation) return
    const updated = await performChatAction('thinking', '更新 Thinking', () => patchConversation({
      thinking_enabled: value !== 'off',
      ...(value === 'off' ? {} : { thinking_effort: value }),
    }))
    if (!updated) setThinking(previous)
  }
  const changePermissionMode = async (value: PermissionMode) => {
    if (isActionBusy()) return
    const previous = permissionMode
    setPermissionMode(value)
    if (!conversation) return
    const updated = await performChatAction(
      'permission-mode',
      '更新权限模式',
      () => patchConversation({ permission_mode: value }),
    )
    if (!updated) setPermissionMode(previous)
  }
  const contextReferences = useMemo(
    () => draftReferences({ text: input, tokens: mentionTokens }),
    [input, mentionTokens],
  )
  const updateInput = (value: string) => {
    setMentionTokens((current) => reconcileMentionTokens(input, value, current))
    setInput(value)
  }
  const selectMention = (option: MentionOption) => {
    const inserted = insertMention(input, option)
    const preserved = reconcileMentionTokens(input, inserted.text, mentionTokens)
    setInput(inserted.text)
    setMentionTokens([...preserved, ...inserted.tokens])
  }
  return (
    <div className="chat-layout">
      <section className="chat-main">
        {commandFeedback && <div className="command-feedback"><MarkdownContent enabled text={commandFeedback} /><button type="button" aria-label="关闭命令提示" onClick={() => setCommandFeedback('')}><X size={14} /></button></div>}
        <div className="chat-scroll" ref={chatViewport} onScroll={handleScroll}>
          <div className="chat-content" ref={chatContent}>
            {historyLoading && !messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>正在读取对话</h2><p>历史消息和运行状态加载完成后即可继续。</p></div>}
            {historyFailed && !messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>对话加载失败</h2><p>当前没有把失败误判为空会话；可在服务恢复后重试。</p><button type="button" onClick={() => void retryHistory()}>重新加载对话</button></div>}
            {!historyLoading && !historyFailed && !messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>开始处理这个项目</h2><p>助手始终可以检查和修改项目；挂载知识库后会按需增加资料检索。</p><div className="prompt-suggestions">{['检查项目结构并说明如何运行', '查找当前项目中最需要关注的代码', '运行测试并分析失败原因'].map((text) => <button key={text} onClick={() => updateInput(text)}>{text}<ArrowRight size={14} /></button>)}</div></div>}
            {messages.map((message, index) => {
              const run = message.id ? runByMessage[message.id] : undefined
              return <MessageCard key={message.id || `${message.role}-${index}`} message={message} run={run} events={run ? events[run.id] || [] : []} actionBusy={Boolean(actionBusy)} onRestart={() => run && void restartRun(run)} onRevert={() => run && void revertRun(run)} onRollback={(mode) => run && void rollbackRun(run, mode)} onFork={() => run && void forkRun(run)} onLoadEvents={() => run && void loadRunEvents(run.id)} />
            })}
          </div>
        </div>
        <div className="chat-composer-dock">{activeRun?.pending_approvals.length ? (
          <ApprovalPopover
            approvals={activeRun.pending_approvals}
            disabled={Boolean(actionBusy)}
            onDecision={(approvalId, decision) => decideApproval(activeRun, approvalId, decision)}
            onResetGrants={resetToolGrants}
          />
        ) : null}
        <ChatComposer
          input={input}
          onInput={updateInput}
          onSubmit={(event) => void submit(event)}
          onStop={() => activeRun && void cancelRun(activeRun)}
          disabled={historyLoading || historyFailed || submitting || Boolean(activeRun) || Boolean(actionBusy)}
          running={Boolean(activeRun)}
          stopDisabled={Boolean(actionBusy) || activeRun?.status === 'canceling'}
          profiles={profiles}
          profileId={profileId}
          onProfile={(value) => { setCommandFeedback(''); void changeProfile(value) }}
          thinking={thinking}
          onThinking={(value) => void changeThinking(value)}
          permissionMode={permissionMode}
          onPermissionMode={(value) => void changePermissionMode(value)}
          agentMode={agentMode}
          onAgentMode={(value) => void changeAgentMode(value)}
          planCompleted={planCompleted}
          skills={skills}
          selectedSkill={selectedSkill}
          onSkill={setSelectedSkill}
          attachments={attachments}
          onFiles={(files) => {
            const error = addFiles(files)
            if (error) setCommandFeedback(error)
          }}
          onRemoveAttachment={removeAttachment}
          mentionOptions={mentionOptions}
          onMention={selectMention}
          contextControl={<ContextPanel projectId={project.id} conversationId={conversation?.id} profileId={profileId} references={contextReferences} open={contextOpen} onOpen={setContextOpen} refreshVersion={contextRefreshVersion} activeRun={activeRun} />}
          floatingControl={showJumpToLatest ? <button type="button" className="chat-jump-latest" aria-label="回到底部" title="回到底部" onClick={jumpToLatest}><ArrowDown size={19} /></button> : null}
          slashCommandOptions={commandOptions}
        />
        </div>
      </section>
      {confirmClear && <ConfirmDialog title="清空当前会话" description="确定清空当前会话的全部消息和运行轨迹？" busy={actionBusy === 'clear'} error={clearError} onClose={() => { if (!actionBusy) setConfirmClear(false) }} onConfirm={() => void clearConversation()} />}
    </div>
  )
}
