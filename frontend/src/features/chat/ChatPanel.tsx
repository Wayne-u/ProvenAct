import { ArrowDown, ArrowRight, Bot, X } from 'lucide-react'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ConfirmDialog } from '../../shared/Dialog'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { ApiError, api, createRun, getRunEvents } from '../../shared/api'
import type {
  AgentMode, ContextCompact, Conversation, ConversationRun, DocumentFolder, KnowledgeBase,
  Message, ModelProfile, Project, RollbackResult, RunEvent, RunReference,
  SkillSummary,
} from '../../shared/types'
import { ApprovalPopover } from './ApprovalPopover'
import { approvalActions } from './approvalActions'
import { ChatComposer } from './ChatComposer'
import type { ThinkingEffort } from './ComposerModelPanel'
import { isActiveRunStatus, loadConversationHistory } from './conversationHistory'
import { ContextPanel } from './ContextPanel'
import { MessageCard } from './MessageCard'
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
import { useActiveRunStream } from './useActiveRunStream'
import { FollowUpQueue } from './FollowUpQueue'
import { useFollowUps } from './useFollowUps'
import { followUpRequest } from './followUpDraft'
import { useConversationSettings } from './useConversationSettings'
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
  const restoredEditingId = useRef<string | null>(null)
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
  const { profileId, thinking, permissionMode, changeProfile, changeThinking, changePermissionMode } = useConversationSettings(conversation, profiles, setCommandFeedback)
  const { attachments, addFiles, removeAttachment, clearAttachments, restoreAttachments } = useDraftAttachments()
  const { options: mentionOptions, error: mentionError } = useMentionOptions(project, knowledgeBases, folders, input)
  const { busy: actionBusy, isBusy: isActionBusy, run: performChatAction } = useChatAction((key, message) => {
    setCommandFeedback(message)
    if (key === 'clear') setClearError(message)
  }, () => setCommandFeedback(''))
  const { decideApproval, resetToolGrants } = approvalActions(conversation?.id, setRuns, performChatAction)
  const loadMessages = useCallback(async (conversationId: string) => {
    const request = ++requestSequence.current
    const snapshot = await loadConversationHistory(conversationId)
    if (request !== requestSequence.current) return undefined
    snapshot.activeEvents.forEach((item) => {
      eventCursor.current[item.run.id] = Math.max(0, ...item.events.map((event) => event.id))
      loadedRunEvents.current.add(item.run.id)
    })
    setMessages(snapshot.messages)
    setRuns((current) => ({ ...current, ...Object.fromEntries(snapshot.runs.map((run) => [run.id, run])) }))
    setEvents((current) => ({ ...current, ...Object.fromEntries(snapshot.activeEvents.map((item) => [item.run.id, item.events])) }))
    return snapshot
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
    if (indexedConversation) setConversation(indexedConversation)
  }, [indexedConversation])
  useEffect(() => {
    if (mentionError) setCommandFeedback(`浏览项目目录失败：${mentionError}`)
  }, [mentionError])
  useEffect(() => { followContent() }, [events, followContent, messages])
  const runByMessage = useMemo(() => Object.fromEntries(Object.values(runs).flatMap((run) => [[run.user_message_id, run], [run.assistant_message_id, run]])), [runs])
  const commandOptions = useMemo(() => projectCommands(skills), [skills])
  const currentConversationId = conversation?.id
  const activeRun = Object.values(runs).find((run) => run.conversation_id === currentConversationId && isActiveRunStatus(run.status))
  const activeRunId = activeRun?.id
  const followUpError = useCallback((message: string) => {
    setCommandFeedback(`排队操作失败：${message}`)
  }, [])
  const refreshPromotedRun = useCallback(() => {
    if (!currentConversationId) return
    void Promise.all([loadMessages(currentConversationId), refreshConversations()]).catch((error) => {
      setCommandFeedback(`刷新排队运行失败：${(error as Error).message}`)
    })
  }, [currentConversationId, loadMessages, refreshConversations])
  const followUps = useFollowUps(
    currentConversationId,
    Boolean(activeRun),
    followUpError,
    refreshPromotedRun,
  )
  useActiveRunStream({ activeRunId, loadMessages, refreshConversations, eventCursor, refreshedTerminalRuns, refreshingTerminalRuns, setRuns, setEvents, setContextRefreshVersion, setFeedback: setCommandFeedback, reloadFollowUps: followUps.reload })
  useEffect(() => {
    const editing = followUps.editing
    if (!editing || editing.conversation_id !== currentConversationId) {
      restoredEditingId.current = null
      return
    }
    if (restoredEditingId.current === editing.id) return
    setInput(editing.composer_text)
    setMentionTokens(editing.mentions)
    restoreAttachments(editing.attachments)
    setSelectedSkill(editing.requested_skill)
    restoredEditingId.current = editing.id
  }, [currentConversationId, followUps.editing, restoreAttachments])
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
  const clearDraft = () => {
    setInput('')
    setMentionTokens([])
    setSelectedSkill(null)
    clearAttachments()
  }
  const queueOrSaveEdit = async () => {
    if (!conversation || !profileId) return
    const request = followUpRequest({
      text: input,
      mentions: mentionTokens,
      attachments,
      profileId,
      thinking,
      permissionMode,
      agentMode,
      selectedSkill,
    })
    if (!request.input.content && !attachments.length) return
    setSubmitting(true)
    const saved = followUps.editing
      ? await followUps.saveEdit(followUps.editing.id, request.input, request.uploads)
      : await followUps.enqueue(request.input, request.uploads)
    if (saved) {
      clearDraft()
      restoredEditingId.current = null
    }
    setSubmitting(false)
  }
  const startRun = async (
    content: string,
    references: RunReference[],
    requestedSkill = selectedSkill,
    composerDraft = { text: input, mentions: mentionTokens },
  ) => {
    if (submitLock.current) return
    if (!profileId) { setCommandFeedback('请先在模型设置中启用对话模型。'); return }
    if (!content.trim() && !attachments.length) { setCommandFeedback('请输入内容或添加附件。'); return }
    submitLock.current = true; pinLatest(); setSubmitting(true); setCommandFeedback('')
    const pendingId = `pending-${Date.now()}`
    const { text: draftInput, mentions: draftTokens } = composerDraft
    setMessages((current) => [...current, { id: pendingId, role: 'user', content: content.trim(), citations: [], references: [], attachments: [], status: 'queued' }])
    setInput(''); setMentionTokens([])
    try {
      const target = await ensureConversation()
      const localAttachments = attachments.filter((item) => item.source === 'local')
      const accepted = await createRun(target.id, {
        content: content.trim(),
        chat_profile_id: profileId,
        thinking_effort: thinking,
        permission_mode: permissionMode,
        agent_mode: agentMode,
        references,
        attachment_ordinals: localAttachments.map((item) => item.ordinal),
        ...(requestedSkill ? {
          requested_skill: requestedSkill,
          skill_arguments: content.trim(),
        } : {}),
      }, localAttachments.map((item) => ({ ordinal: item.ordinal, file: item.file })))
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
      if (error instanceof ApiError && error.code === 'run_already_active' && conversation) {
        const snapshot = await loadMessages(conversation.id)
        const active = snapshot?.runs.find((run) => isActiveRunStatus(run.status))
        if (active) {
          const queued = await followUps.reload()
          if (queued.length) {
            setMessages((current) => current.filter((message) => message.id !== pendingId))
            setInput(draftInput); setMentionTokens(draftTokens)
            setCommandFeedback('当前已有一条待处理消息，输入已保留。')
            return
          }
          const request = followUpRequest({
            text: draftInput, mentions: draftTokens, attachments, profileId,
            thinking, permissionMode, agentMode, selectedSkill: requestedSkill,
          })
          const saved = await followUps.enqueue({
            ...request.input,
            content,
            ...(requestedSkill ? { requested_skill: requestedSkill, skill_arguments: content } : {}),
          }, request.uploads)
          setMessages((current) => current.filter((message) => message.id !== pendingId))
          if (saved) {
            clearDraft()
            setCommandFeedback('已接入当前运行，输入已加入待处理。')
          } else {
            setInput(draftInput); setMentionTokens(draftTokens)
          }
          return
        }
      }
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
    if ((!value && !attachments.length) || submitting || isActionBusy()) return
    if (followUps.items.length && !followUps.editing) {
      setCommandFeedback('当前已有一条排队或引导消息，请等待处理完成。')
      return
    }
    if (followUps.editing || activeRun) { await queueOrSaveEdit(); return }
    if (attachments.length || selectedSkill) { await startRun(value, references); return }
    const slash = parseSlashCommand(value)
    if (!slash) { await startRun(value, references); return }
    try {
      const skillCommand = commandOptions.find((command) => command.name === slash.name && command.skill)
      if (skillCommand?.skill) {
        setSelectedSkill(skillCommand.skill); setInput(slash.argument)
        if (slash.argument) await startRun(
          slash.argument, references, skillCommand.skill,
          { text: slash.argument, mentions: [] },
        )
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
        setInput(''); setMentionTokens([]); await changeThinking(level)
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
      await followUps.reload()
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
      if (mode !== 'code') await followUps.reload()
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
  const draftEmpty = !input && !mentionTokens.length && !attachments.length && !selectedSkill
  const editFollowUp = async (id: string) => {
    if (!draftEmpty) {
      setCommandFeedback('请先发送或清除当前草稿，再编辑排队消息。')
      return
    }
    await followUps.beginEdit(id)
  }
  const cancelFollowUpEditing = async () => {
    if (!followUps.editing) return
    const canceled = await followUps.cancelEdit(followUps.editing.id)
    if (canceled) clearDraft()
  }
  const deleteQueuedFollowUp = async (id: string) => {
    const editing = followUps.editing?.id === id
    if (await followUps.remove(id)) {
      if (editing) clearDraft()
      restoredEditingId.current = null
    }
  }
  const steerFollowUp = async (id: string) => {
    if (!activeRun?.generation_id) return
    await followUps.steer(id, activeRun.id, activeRun.generation_id)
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
        {showJumpToLatest ? <button type="button" className="chat-jump-latest" aria-label="回到底部" title="回到底部" onClick={jumpToLatest}><ArrowDown size={19} /></button> : null}
        <ChatComposer
          input={input}
          onInput={updateInput}
          onSubmit={(event) => void submit(event)}
          onStop={() => activeRun && void cancelRun(activeRun)}
          disabled={historyLoading || historyFailed || submitting || Boolean(actionBusy)}
          followUpBlocked={Boolean(followUps.items.length && !followUps.editing)}
          agentDisabled={Boolean(activeRun) || historyLoading || historyFailed || submitting || Boolean(actionBusy)}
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
          slashCommandOptions={activeRun ? [] : commandOptions}
          queueControl={<FollowUpQueue items={followUps.items} busyId={followUps.busyId} canEdit={Boolean(draftEmpty)} canSteer={Boolean(activeRun?.generation_id)} onSteer={(id) => void steerFollowUp(id)} onEdit={(id) => void editFollowUp(id)} onDelete={(id) => void deleteQueuedFollowUp(id)} />}
          editingLabel={followUps.editing ? '正在编辑排队消息' : undefined}
          onCancelEdit={() => void cancelFollowUpEditing()}
        />
        </div>
      </section>
      {confirmClear && <ConfirmDialog title="清空当前会话" description="确定清空当前会话的全部消息和运行轨迹？" busy={actionBusy === 'clear'} error={clearError} onClose={() => { if (!actionBusy) setConfirmClear(false) }} onConfirm={() => void clearConversation()} />}
    </div>
  )
}
