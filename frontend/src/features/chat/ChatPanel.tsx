import { ArrowRight, Bot, X } from 'lucide-react'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ConfirmDialog } from '../../shared/Dialog'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { api, createRun, getRun, getRunEvents, streamRun } from '../../shared/api'
import type {
  Conversation,
  ConversationRun,
  DocumentFolder,
  EvaluationDataset,
  KnowledgeBase,
  MemoryCompactResult,
  Message,
  ModelProfile,
  RunEvent,
  RunMode,
} from '../../shared/types'
import { Modal } from '../../app/AppPrimitives'
import { ragUnavailableMessage } from '../rag/capability'
import { RagStatusNotice } from '../rag/RagStatusNotice'
import { ChatComposer } from './ChatComposer'
import { ContextPanel } from './ContextPanel'
import { MessageCard } from './MessageCard'
import { parseAgentCommand, parseSlashCommand, slashCommands } from './commands'
import { mentionedFolderIds, stripFolderMentions } from './mentions'
import type { ResearchPreferences } from './ResearchSettingsPopover'
import { WorkspacePicker } from './WorkspacePicker'

type ThinkingEffort = 'off' | 'low' | 'medium' | 'high' | 'xhigh'
const activeStatuses = new Set(['queued', 'running', 'awaiting_approval', 'canceling'])
const disabledProfileMessage = '当前会话使用的模型已被禁用，请重新选择模型。'

function storedResearchPreferences(): ResearchPreferences {
  try {
    const value = JSON.parse(localStorage.getItem('research-preferences') || '{}')
    return {
      parallel: [1, 2, 3].includes(value.parallel) ? value.parallel : 3,
      tools: Number.isInteger(value.tools) && value.tools >= 16 && value.tools <= 64 ? value.tools : 24,
    }
  } catch {
    return { parallel: 3, tools: 24 }
  }
}

export function ChatPanel({ kb, conversationId, conversations, profiles, refreshConversations, upsertConversation }: {
  kb: KnowledgeBase
  conversationId?: string
  conversations: Conversation[]
  profiles: ModelProfile[]
  refreshConversations: () => Promise<void>
  upsertConversation: (conversation: Conversation) => void
}) {
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [runs, setRuns] = useState<Record<string, ConversationRun>>({})
  const [events, setEvents] = useState<Record<string, RunEvent[]>>({})
  const [input, setInput] = useState('')
  const [profileId, setProfileId] = useState('')
  const [thinking, setThinking] = useState<ThinkingEffort>('off')
  const [deepResearch, setDeepResearch] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [preferences, setPreferences] = useState(storedResearchPreferences)
  const [submitting, setSubmitting] = useState(false)
  const [commandFeedback, setCommandFeedback] = useState('')
  const [evaluationDatasets, setEvaluationDatasets] = useState<EvaluationDataset[]>([])
  const [evaluationDatasetId, setEvaluationDatasetId] = useState('')
  const [evaluationMessageId, setEvaluationMessageId] = useState<string | null>(null)
  const [newConversationTitle, setNewConversationTitle] = useState('新对话')
  const [confirmClear, setConfirmClear] = useState(false)
  const [contextOpen, setContextOpen] = useState(false)
  const [contextRefreshVersion, setContextRefreshVersion] = useState(0)
  const [workspaceRoot, setWorkspaceRoot] = useState<string | null>(() => localStorage.getItem('code-workspace-root'))
  const requestSequence = useRef(0)
  const eventCursor = useRef<Record<string, number>>({})
  const loadedRunEvents = useRef(new Set<string>())
  const refreshedTerminalRuns = useRef(new Set<string>())
  const bottom = useRef<HTMLDivElement>(null)
  const chatScroll = useRef<HTMLDivElement>(null)
  const followLatest = useRef(true)
  const navigate = useNavigate()

  const loadMessages = useCallback(async (conversationId: string) => {
    const request = ++requestSequence.current
    const history = await api<Message[]>(`/conversations/${conversationId}/messages`)
    const runIds = [...new Set(history.flatMap((message) => message.run_id ? [message.run_id] : []))]
    const runSnapshots = await Promise.all(runIds.map(getRun))
    const activeSnapshots = await Promise.all(runSnapshots.filter((run) => activeStatuses.has(run.status)).map(async (run) => ({ run, events: await getRunEvents(run.id) })))
    if (request !== requestSequence.current) return
    activeSnapshots.forEach((item) => {
      eventCursor.current[item.run.id] = Math.max(0, ...item.events.map((event) => event.id))
      loadedRunEvents.current.add(item.run.id)
    })
    setMessages(history)
    setRuns((current) => ({ ...current, ...Object.fromEntries(runSnapshots.map((run) => [run.id, run])) }))
    setEvents((current) => ({ ...current, ...Object.fromEntries(activeSnapshots.map((item) => [item.run.id, item.events])) }))
  }, [])

  const indexedConversation = conversationId ? conversations.find((item) => item.id === conversationId) : undefined
  const indexedConversationId = indexedConversation?.id

  useEffect(() => {
    let active = true
    void Promise.all([
      api<DocumentFolder[]>(`/knowledge-bases/${kb.id}/folders`),
      api<EvaluationDataset[]>(`/evaluations/datasets?knowledge_base_id=${kb.id}`),
    ]).then(([folderItems, datasets]) => {
      if (!active) return
      setFolders(folderItems)
      setEvaluationDatasets(datasets); setEvaluationDatasetId(datasets[0]?.id || '')
    })
    return () => { active = false }
  }, [kb.id])

  useEffect(() => {
    requestSequence.current += 1
    eventCursor.current = {}
    loadedRunEvents.current.clear()
    refreshedTerminalRuns.current.clear()
    setMessages([]); setRuns({}); setEvents({})
    if (!indexedConversationId) { setConversation(null); return }
    followLatest.current = true
    void loadMessages(indexedConversationId)
    return () => { requestSequence.current += 1 }
  }, [indexedConversationId, kb.id, loadMessages])

  useEffect(() => {
    if (indexedConversation) {
      setConversation(indexedConversation)
      const savedProfile = profiles.find((item) => item.id === indexedConversation.chat_profile_id)
      setProfileId(savedProfile?.id || '')
      setCommandFeedback((current) => indexedConversation.chat_profile_id && !savedProfile
        ? disabledProfileMessage
        : current === disabledProfileMessage ? '' : current)
      setThinking(indexedConversation.thinking_enabled ? indexedConversation.thinking_effort : 'off')
      return
    }
    if (!conversationId) {
      setProfileId(profiles.find((item) => item.is_default)?.id || profiles[0]?.id || '')
      setThinking('off')
    }
  }, [conversationId, indexedConversation, profiles])

  useEffect(() => {
    localStorage.setItem('research-preferences', JSON.stringify(preferences))
  }, [preferences])
  useEffect(() => {
    if (workspaceRoot) localStorage.setItem('code-workspace-root', workspaceRoot)
    else localStorage.removeItem('code-workspace-root')
  }, [workspaceRoot])
  useEffect(() => {
    if (!kb.retrieval_available) {
      setDeepResearch(false)
      setSettingsOpen(false)
    }
  }, [kb.retrieval_available])
  useEffect(() => { if (followLatest.current) bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, events])

  const runByMessage = useMemo(() => Object.fromEntries(Object.values(runs).map((run) => [run.assistant_message_id, run])), [runs])
  const activeRun = Object.values(runs).find((run) => run.conversation_id === conversation?.id && activeStatuses.has(run.status))
  const activeRunId = activeRun?.id
  useEffect(() => {
    if (!activeRunId) return
    const controller = new AbortController()
    let lastId = eventCursor.current[activeRunId] || 0
    let snapshotTimer: number | undefined
    const applyRunSnapshot = async (run: ConversationRun) => {
      if (controller.signal.aborted) return
      setRuns((current) => ({ ...current, [run.id]: run }))
      if (!activeStatuses.has(run.status) && !refreshedTerminalRuns.current.has(run.id)) {
        refreshedTerminalRuns.current.add(run.id)
        await loadMessages(run.conversation_id)
        setContextRefreshVersion((value) => value + 1)
      }
    }
    const updateEvent = (event: RunEvent) => {
      if (event.id <= lastId) return
      lastId = Math.max(lastId, event.id)
      eventCursor.current[activeRunId] = lastId
      setEvents((current) => {
        const prior = current[activeRunId] || []
        return prior.some((item) => item.id === event.id) ? current : { ...current, [activeRunId]: [...prior, event] }
      })
      if (event.event_type === 'tool_started' || event.event_type === 'tool_finished') {
        setRuns((current) => {
          const run = current[activeRunId]
          if (!run) return current
          const counted = event.event_type === 'tool_finished' && event.tool?.tool_name !== 'submit_research_step'
          return {
            ...current,
            [activeRunId]: {
              ...run,
              current_activity: event.event_type === 'tool_started' ? `正在${event.title}` : `${event.title}已完成`,
              tool_calls_used: Math.min(run.max_tool_calls, run.tool_calls_used + Number(counted)),
            },
          }
        })
        return
      }
      window.clearTimeout(snapshotTimer)
      snapshotTimer = window.setTimeout(() => {
        void getRun(activeRunId).then(applyRunSnapshot)
      }, 75)
    }
    const consume = async () => {
      while (!controller.signal.aborted) {
        try {
          lastId = await streamRun(activeRunId, lastId, updateEvent, controller.signal)
          const run = await getRun(activeRunId)
          if (controller.signal.aborted) return
          await applyRunSnapshot(run)
          if (!activeStatuses.has(run.status)) return
        } catch (error) {
          if ((error as Error).name === 'AbortError' || controller.signal.aborted) return
          setCommandFeedback(`事件流正在重连：${(error as Error).message}`)
          await new Promise((resolve) => window.setTimeout(resolve, 600))
        }
      }
    }
    void consume()
    return () => { controller.abort(); window.clearTimeout(snapshotTimer) }
  }, [activeRunId, loadMessages])

  const createConversation = async (title = newConversationTitle) => {
    const created = await api<Conversation>('/conversations', {
      method: 'POST',
      body: JSON.stringify({ knowledge_base_id: kb.id, title, chat_profile_id: profileId || null, thinking_enabled: thinking !== 'off', thinking_effort: thinking === 'off' ? 'medium' : thinking }),
    })
    setConversation(created); setMessages([]); upsertConversation(created); setNewConversationTitle('新对话')
    navigate(`/kb/${kb.id}/chat/${created.id}`, { replace: true })
    return created
  }
  const ensureConversation = () => conversation ? Promise.resolve(conversation) : createConversation()
  const patchConversation = async (changes: Partial<Pick<Conversation, 'title' | 'chat_profile_id' | 'thinking_enabled' | 'thinking_effort'>>) => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}`, { method: 'PATCH', body: JSON.stringify(changes) })
    setConversation(updated)
    upsertConversation(updated)
  }
  const dropConversationRuns = (conversationId: string) => {
    const ids = Object.values(runs).filter((run) => run.conversation_id === conversationId).map((run) => run.id)
    ids.forEach((id) => { delete eventCursor.current[id]; loadedRunEvents.current.delete(id) })
    ids.forEach((id) => refreshedTerminalRuns.current.delete(id))
    setRuns((current) => Object.fromEntries(Object.entries(current).filter(([, run]) => run.conversation_id !== conversationId)))
    setEvents((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !ids.includes(id))))
  }

  const startRun = async (raw: string, mode: RunMode, overrides?: Partial<ResearchPreferences>) => {
    if (!profileId) { setCommandFeedback('请先在模型设置中启用对话模型。'); return }
    const explicitIds = mentionedFolderIds(raw, folders)
    if ((mode === 'deep_research' || explicitIds.length > 0) && !kb.retrieval_available) {
      setCommandFeedback(ragUnavailableMessage(kb))
      return
    }
    const clean = stripFolderMentions(raw, folders)
    if (!clean) { setCommandFeedback('请输入研究目标或实际问题。'); return }
    const currentPreferences = { ...preferences, ...overrides }
    followLatest.current = true
    setSubmitting(true); setCommandFeedback('')
    try {
      const target = await ensureConversation()
      const accepted = await createRun(target.id, {
        mode,
        content: clean,
        chat_profile_id: profileId,
        thinking_effort: thinking,
        retrieval_folder_ids: explicitIds,
        code_tools_enabled: Boolean(workspaceRoot),
        workspace_root: workspaceRoot,
        max_parallel_agents: currentPreferences.parallel,
        max_tool_calls: currentPreferences.tools,
      })
      setRuns((current) => ({ ...current, [accepted.run.id]: accepted.run }))
      setEvents((current) => ({ ...current, [accepted.run.id]: [] }))
      refreshedTerminalRuns.current.delete(accepted.run.id)
      setInput('')
      if (mode === 'deep_research') { setDeepResearch(false); setSettingsOpen(false) }
      await Promise.all([loadMessages(target.id), refreshConversations()])
    } catch (error) {
      setCommandFeedback(`创建运行失败：${(error as Error).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  const compactMemory = async () => {
    if (!conversation) throw new Error('当前还没有可更新的会话')
    return api<MemoryCompactResult>(`/conversations/${conversation.id}/compact`, { method: 'POST' })
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const value = input.trim()
    if (!value || submitting || activeRun) return
    const slash = parseSlashCommand(value)
    if (!slash) { await startRun(value, deepResearch ? 'deep_research' : 'chat'); return }
    try {
      if (slash.name === '/clear') { setConfirmClear(true); return }
      if (slash.name === '/new') {
        setInput(''); setNewConversationTitle(slash.argument || '新对话')
        setConversation(null); setMessages([]); setRuns({}); setEvents({})
        navigate(`/kb/${kb.id}/chat`); return
      }
      if (slash.name === '/rename') {
        if (!conversation || !slash.argument) throw new Error('用法：/rename <名称>')
        setInput(''); await patchConversation({ title: slash.argument }); return
      }
      if (slash.name === '/model') { setCommandFeedback('请在输入框下方选择模型。'); return }
      if (slash.name === '/thinking') {
        const level = slash.argument as ThinkingEffort
        if (!['off', 'low', 'medium', 'high', 'xhigh'].includes(level)) throw new Error('用法：/thinking <off|low|medium|high|xhigh>')
        setInput(''); setThinking(level)
        await patchConversation({ thinking_enabled: level !== 'off', ...(level === 'off' ? {} : { thinking_effort: level }) }); return
      }
      if (slash.name === '/context') { setInput(''); setContextOpen(true); return }
      if (slash.name === '/compact') {
        setInput('')
        const result = await compactMemory()
        setContextRefreshVersion((value) => value + 1)
        const labels = { compacted: '记忆已更新，旧历史已压缩。', refreshed: '记忆已刷新。', not_needed: '当前没有需要更新的内容。' }
        setCommandFeedback(labels[result.status]); return
      }
      if (slash.name === '/help') { setCommandFeedback(slashCommands.map((item) => `- \`${item.usage}\` — ${item.description}`).join('\n')); return }
      if (slash.name === '/agent') {
        const command = parseAgentCommand(slash.argument)
        const next = { parallel: command.parallel || preferences.parallel, tools: command.tools || preferences.tools }
        if (!stripFolderMentions(command.objective, folders)) {
          setPreferences(next); setDeepResearch(true); setSettingsOpen(true); setInput(''); return
        }
        await startRun(command.objective, 'deep_research', next); return
      }
      setCommandFeedback(`未知命令：\`${slash.name}\`。输入 \`/help\` 查看可用命令。`)
    } catch (error) {
      setCommandFeedback((error as Error).message)
    }
  }

  const clearConversation = async () => {
    if (!conversation) return
    await api(`/conversations/${conversation.id}/messages`, { method: 'DELETE' })
    dropConversationRuns(conversation.id); setMessages([]); setConfirmClear(false)
    setContextRefreshVersion((value) => value + 1)
    await refreshConversations()
  }
  const cancelRun = async (run: ConversationRun) => {
    const updated = await api<ConversationRun>(`/runs/${run.id}/cancel`, { method: 'POST' })
    setRuns((current) => ({ ...current, [updated.id]: updated }))
  }
  const restartRun = async (run: ConversationRun) => {
    const updated = await api<ConversationRun>(`/runs/${run.id}/restart`, { method: 'POST' })
    setRuns((current) => ({ ...current, [updated.id]: updated }))
    setEvents((current) => ({ ...current, [updated.id]: [] }))
    eventCursor.current[updated.id] = 0
    loadedRunEvents.current.delete(updated.id)
    refreshedTerminalRuns.current.delete(updated.id)
    await loadMessages(run.conversation_id)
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
  const addMessageToEvaluation = async () => {
    if (!evaluationMessageId || !evaluationDatasetId) return
    await api(`/evaluations/datasets/${evaluationDatasetId}/cases/from-message/${evaluationMessageId}`, { method: 'POST' })
    setEvaluationMessageId(null)
  }
  const decideApproval = async (run: ConversationRun, approvalId: string, decision: 'approve' | 'reject') => {
    const updated = await api<ConversationRun>(`/runs/${run.id}/approvals/${approvalId}`, { method: 'POST', body: JSON.stringify({ decision }) })
    setRuns((current) => ({ ...current, [updated.id]: updated }))
  }
  const contextScopeIds = useMemo(() => mentionedFolderIds(input, folders), [folders, input])

  return (
    <div className="chat-layout">
      <section className="chat-main">
        <RagStatusNotice kb={kb} />
        {commandFeedback && <div className="command-feedback"><MarkdownContent enabled text={commandFeedback} /><button type="button" aria-label="关闭命令提示" onClick={() => setCommandFeedback('')}><X size={14} /></button></div>}
        <div className="chat-scroll" ref={chatScroll} onScroll={() => { const element = chatScroll.current; if (element) followLatest.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80 }}>
          {!messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>从知识库开始提问</h2><p>普通问题由助手按需调用工具；复杂任务可开启深度研究。</p><div className="prompt-suggestions">{['总结这批资料的核心内容', '有哪些值得注意的关键结论？', '比较不同文档中的相关观点'].map((text) => <button key={text} onClick={() => setInput(text)}>{text}<ArrowRight size={14} /></button>)}</div></div>}
          {messages.map((message, index) => {
            const run = message.id ? runByMessage[message.id] : undefined
            return <MessageCard key={message.id || `${message.role}-${index}`} message={message} run={run} events={run ? events[run.id] || [] : []} folders={folders} canEvaluate={evaluationDatasets.length > 0} onEvaluate={() => setEvaluationMessageId(message.id || null)} onCancel={() => run && void cancelRun(run)} onRestart={() => run && void restartRun(run)} onLoadEvents={() => run && void loadRunEvents(run.id)} onApproval={(approvalId, decision) => run ? decideApproval(run, approvalId, decision) : Promise.resolve()} />
          })}
          <div ref={bottom} />
        </div>
        <ChatComposer input={input} onInput={setInput} onSubmit={(event) => void submit(event)} disabled={submitting || Boolean(activeRun)} profiles={profiles} profileId={profileId} onProfile={(value) => { setCommandFeedback(''); setProfileId(value); void patchConversation({ chat_profile_id: value }) }} thinking={thinking} onThinking={(value) => { setThinking(value); void patchConversation({ thinking_enabled: value !== 'off', ...(value === 'off' ? {} : { thinking_effort: value }) }) }} folders={folders} deepResearch={deepResearch} deepResearchAvailable={kb.retrieval_available} onDeepResearch={setDeepResearch} researchPreferences={preferences} onResearchPreferences={setPreferences} settingsOpen={settingsOpen} onSettingsOpen={setSettingsOpen} contextControl={<ContextPanel knowledgeBaseId={kb.id} conversationId={conversation?.id} profileId={profileId} thinking={thinking} mode={deepResearch ? 'deep_research' : 'chat'} folderIds={contextScopeIds} open={contextOpen} onOpen={setContextOpen} refreshVersion={contextRefreshVersion} active={Boolean(activeRun)} onCompact={compactMemory} codeToolsEnabled={Boolean(workspaceRoot)} workspaceRoot={workspaceRoot} />} workspaceControl={<WorkspacePicker value={workspaceRoot} disabled={submitting || Boolean(activeRun)} onChange={setWorkspaceRoot} />} />
      </section>
      {confirmClear && <ConfirmDialog title="清空当前会话" description="确定清空当前会话的全部消息和运行轨迹？" onClose={() => setConfirmClear(false)} onConfirm={() => void clearConversation()} />}
      {evaluationMessageId && <Modal title="加入评测集" onClose={() => setEvaluationMessageId(null)}><label>评测集<select value={evaluationDatasetId} onChange={(event) => setEvaluationDatasetId(event.target.value)}>{evaluationDatasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><p>将保存该轮实际检索文件夹范围，并以草稿状态等待审核。</p><button className="primary wide" onClick={() => void addMessageToEvaluation()}>加入评测</button></Modal>}
    </div>
  )
}
