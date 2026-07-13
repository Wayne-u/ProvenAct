import {
  ArrowRight,
  Bot,
  Brain,
  Database,
  FlaskConical,
  Folder,
  MessageSquareText,
  Pencil,
  Plus,
  Search,
  Send,
  Trash2,
  X,
} from 'lucide-react'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ConfirmDialog, TextInputDialog } from '../../shared/Dialog'
import { MarkdownContent } from '../../shared/MarkdownContent'
import { api, ChatStreamError, streamChat } from '../../shared/api'
import type {
  Conversation,
  DocumentFolder,
  EvaluationDataset,
  KnowledgeBase,
  Message,
  ModelProfile,
  RetrievalTrace,
} from '../../shared/types'
import { Modal } from '../../app/AppPrimitives'
import { CommandMenu } from './CommandMenu'
import { matchingCommands, parseSlashCommand, slashCommands } from './commands'
import {
  folderPath,
  mentionedFolderIds,
  mentionSearchTerm,
  replaceActiveMention,
  stripFolderMentions,
} from './mentions'

export function ChatPanel({ kb }: { kb: KnowledgeBase }) {
  const navigate = useNavigate()
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [profiles, setProfiles] = useState<ModelProfile[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [evaluationDatasets, setEvaluationDatasets] = useState<EvaluationDataset[]>([])
  const [evaluationMessageId, setEvaluationMessageId] = useState<string | null>(null)
  const [evaluationDatasetId, setEvaluationDatasetId] = useState('')
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [trace, setTrace] = useState<RetrievalTrace | null>(null)
  const [profileId, setProfileId] = useState('')
  const [thinking, setThinking] = useState(false)
  const [effort, setEffort] = useState<'low' | 'medium' | 'high' | 'xhigh'>('medium')
  const [renderMarkdown, setRenderMarkdown] = useState(true)
  const bottom = useRef<HTMLDivElement>(null)
  const chatScroll = useRef<HTMLDivElement>(null)
  const followLatest = useRef(true)
  const modelSelect = useRef<HTMLSelectElement>(null)
  const composerInput = useRef<HTMLTextAreaElement>(null)
  const [commandIndex, setCommandIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [renameItem, setRenameItem] = useState<Conversation | null>(null)
  const [renameTitle, setRenameTitle] = useState('')
  const [deleteItem, setDeleteItem] = useState<Conversation | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [commandFeedback, setCommandFeedback] = useState('')
  const commands = matchingCommands(input)
  const mentionTerm = mentionSearchTerm(input, folders)
  const mentionSuggestions = mentionTerm === null ? [] : folders.filter((folder) => folderPath(folder, folders).toLowerCase().includes(mentionTerm.toLowerCase())).slice(0, 8)

  useEffect(() => {
    if (followLatest.current) bottom.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])
  useEffect(() => { setCommandIndex(0) }, [input])
  useEffect(() => { setMentionIndex(0) }, [mentionSuggestions.length])
  useEffect(() => {
    let active = true
    setConversation(null); setMessages([]); setTrace(null)
    void Promise.all([
      api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`),
      api<ModelProfile[]>('/model-profiles'),
      api<DocumentFolder[]>(`/knowledge-bases/${kb.id}/folders`),
      api<EvaluationDataset[]>(`/evaluations/datasets?knowledge_base_id=${kb.id}`),
    ]).then(async ([items, modelProfiles, folderItems, datasetItems]) => {
      if (!active) return
      const chatProfiles = modelProfiles.filter((item) => item.kind === 'chat')
      setConversations(items); setProfiles(chatProfiles); setFolders(folderItems)
      setEvaluationDatasets(datasetItems); setEvaluationDatasetId(datasetItems[0]?.id || '')
      setProfileId(chatProfiles.find((item) => item.is_default)?.id || chatProfiles[0]?.id || '')
      if (!items[0]) return
      const latest = items[0]
      const history = await api<Message[]>(`/conversations/${latest.id}/messages`)
      if (active) {
        setConversation(latest); setMessages(history)
        setProfileId(latest.chat_profile_id || chatProfiles.find((item) => item.is_default)?.id || '')
        setThinking(latest.thinking_enabled); setEffort(latest.thinking_effort)
      }
    })
    return () => { active = false }
  }, [kb.id])
  useEffect(() => {
    if (!conversation) return
    let active = true
    const poll = async () => {
      const current = await api<Message[]>(`/conversations/${conversation.id}/messages`)
      if (active) setMessages(current)
    }
    void poll()
    const timer = setInterval(() => void poll(), 1500)
    return () => { active = false; clearInterval(timer) }
  }, [conversation])

  const refreshConversations = async (conversationId?: string) => {
    const items = await api<Conversation[]>(`/conversations?knowledge_base_id=${kb.id}`)
    setConversations(items)
    const targetId = conversationId || conversation?.id
    if (targetId) setConversation(items.find((item) => item.id === targetId) || conversation)
  }
  const openConversation = async (item: Conversation) => {
    if (sending) return
    followLatest.current = true
    setConversation(item); setTrace(null)
    setProfileId(item.chat_profile_id || profiles.find((profile) => profile.is_default)?.id || '')
    setThinking(item.thinking_enabled); setEffort(item.thinking_effort)
    setMessages(await api<Message[]>(`/conversations/${item.id}/messages`))
  }
  const createConversation = async (title = '新对话') => {
    followLatest.current = true
    const created = await api<Conversation>('/conversations', {
      method: 'POST',
      body: JSON.stringify({ knowledge_base_id: kb.id, title, chat_profile_id: profileId || null, thinking_enabled: thinking, thinking_effort: effort }),
    })
    setConversation(created); setMessages([]); setTrace(null)
    setConversations((items) => [created, ...items])
    return created
  }
  const ensureConversation = async () => {
    if (conversation) return conversation
    return createConversation()
  }
  const patchConversation = async (changes: Partial<Pick<Conversation, 'title' | 'chat_profile_id' | 'thinking_enabled' | 'thinking_effort'>>) => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}`, { method: 'PATCH', body: JSON.stringify(changes) })
    setConversation(updated)
    setConversations((items) => items.map((item) => item.id === updated.id ? updated : item))
  }
  const renameConversation = async () => {
    const item = renameItem
    const title = renameTitle.trim()
    if (!item) return
    if (!title) return
    const updated = await api<Conversation>(`/conversations/${item.id}`, { method: 'PATCH', body: JSON.stringify({ title }) })
    setConversations((items) => items.map((current) => current.id === updated.id ? updated : current))
    if (conversation?.id === updated.id) setConversation(updated)
    setRenameItem(null)
  }
  const clearConversation = async () => {
    if (!conversation) { setMessages([]); setTrace(null); setConfirmClear(false); return }
    await api(`/conversations/${conversation.id}/messages`, { method: 'DELETE' })
    setMessages([]); setTrace(null); setConfirmClear(false); await refreshConversations()
  }
  const resetRetrievalScope = async () => {
    if (!conversation) return
    const updated = await api<Conversation>(`/conversations/${conversation.id}/retrieval-scope/reset`, { method: 'POST' })
    setConversation(updated)
    setConversations((items) => items.map((item) => item.id === updated.id ? updated : item))
  }
  const removeConversation = async (item: Conversation) => {
    await api(`/conversations/${item.id}`, { method: 'DELETE' })
    setDeleteItem(null)
    const remaining = conversations.filter((current) => current.id !== item.id)
    setConversations(remaining)
    if (conversation?.id === item.id) {
      if (remaining[0]) await openConversation(remaining[0])
      else { setConversation(null); setMessages([]); setTrace(null) }
    }
  }
  const send = async (event: FormEvent) => {
    event.preventDefault(); const question = input.trim(); if (!question || sending || messages.some((message) => message.role === 'assistant' && ['queued', 'running'].includes(message.status || ''))) return
    const slash = parseSlashCommand(question)
    if (slash) {
      const { name: command, argument } = slash
      setInput('')
      setCommandFeedback('')
      try {
        if (command === '/clear') { setConfirmClear(true); return }
        if (command === '/new') { await createConversation(argument || '新对话'); return }
        if (command === '/rename') {
          if (!conversation || !argument) { setCommandFeedback('用法：`/rename <名称>`'); return }
          await patchConversation({ title: argument }); return
        }
        if (command === '/model') { modelSelect.current?.focus(); setCommandFeedback('已定位到模型选择器。'); return }
        if (command === '/thinking') {
          const levels = ['off', 'low', 'medium', 'high', 'xhigh']
          if (!levels.includes(argument)) { setCommandFeedback('用法：`/thinking <off|low|medium|high|xhigh>`'); return }
          const enabled = argument !== 'off'; setThinking(enabled)
          if (enabled) setEffort(argument as 'low' | 'medium' | 'high' | 'xhigh')
          await patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: argument as 'low' | 'medium' | 'high' | 'xhigh' } : {}) })
          setCommandFeedback(`Thinking 已设置为 ${argument}。`); return
        }
        if (command === '/help') { setCommandFeedback(slashCommands.map((item) => `- \`${item.usage}\` — ${item.description}`).join('\n')); return }
        if (command === '/agent') {
          const resetsAgentScope = /@全部资料|从\s*全部资料中|基于\s*全部资料|检索\s*全部资料|在\s*整个知识库中|不要限制文件夹/.test(argument)
          const explicitFolderIds = mentionedFolderIds(argument, folders)
          const folderIds = resetsAgentScope ? [] : explicitFolderIds.length ? explicitFolderIds : conversation?.active_retrieval_folder_ids || []
          const objective = stripFolderMentions(argument, folders)
          if (!objective) {
            navigate('/agents?create=1', { state: { knowledgeBaseId: kb.id, conversationId: conversation?.id || null, folderIds } })
            return
          }
          const created = await api<{ id: string }>('/agent/tasks', { method: 'POST', body: JSON.stringify({ knowledge_base_id: kb.id, conversation_id: conversation?.id || null, objective, model_profile_id: profileId, thinking_effort: thinking ? effort : 'off', retrieval_folder_ids: folderIds }) })
          navigate(`/agents/${created.id}`); return
        }
        setCommandFeedback(`未知命令：\`${command}\`。输入 \`/help\` 查看可用命令。`)
      } catch (value) {
        setCommandFeedback(`命令执行失败：${(value as Error).message}`)
      }
      return
    }
    const resetsScope = /@全部资料|从\s*全部资料中|基于\s*全部资料|检索\s*全部资料|在\s*整个知识库中|不要限制文件夹/.test(question)
    const explicitMentionIds = mentionedFolderIds(question, folders)
    const scopeAction = resetsScope ? 'reset' : explicitMentionIds.length ? 'set' : 'inherit'
    const effectiveMentionIds = resetsScope ? [] : explicitMentionIds
    const cleanQuestion = stripFolderMentions(question, folders)
    if (!cleanQuestion) { setCommandFeedback('请输入去除文件夹范围后的实际问题。'); return }
    followLatest.current = true
    setInput(''); setCommandFeedback(''); setSending(true); setTrace(null)
    const selectedProfile = profiles.find((profile) => profile.id === profileId)
    setMessages((current) => [...current, { role: 'user', content: cleanQuestion, citations: [], retrieval_folder_ids: effectiveMentionIds, scope_source: scopeAction === 'set' ? 'mention' : scopeAction === 'reset' ? 'reset' : 'inherited', status: 'succeeded' }, { role: 'assistant', content: '', citations: [], model_label: selectedProfile ? `${selectedProfile.name} · ${selectedProfile.model}` : '', status: 'queued' }])
    try {
      const currentConversation = await ensureConversation()
      await streamChat(currentConversation.id, cleanQuestion, {
        retrieval: setTrace,
        token: (token, replace) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, content: replace ? token : message.content + token, status: 'succeeded' } : message)),
        citations: (citations) => setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, citations } : message)),
      }, { chat_profile_id: profileId, thinking_enabled: thinking, thinking_effort: effort, retrieval_folder_ids: effectiveMentionIds, scope_action: scopeAction })
      await refreshConversations(currentConversation.id)
    } catch (value) {
      const failure = value as ChatStreamError
      setMessages((current) => current.map((message, index) => index === current.length - 1 ? { ...message, id: failure.messageId, status: 'failed', error: failure.message, locally_retryable: failure.locallyRetryable } : message))
    } finally { setSending(false) }
  }

  const retryLocal = async (message: Message) => {
    if (!message.id) return
    await api(`/messages/${message.id}/retry-local`, { method: 'POST' })
    if (conversation) setMessages(await api<Message[]>(`/conversations/${conversation.id}/messages`))
  }
  const addMessageToEvaluation = async () => {
    if (!evaluationMessageId || !evaluationDatasetId) return
    await api(`/evaluations/datasets/${evaluationDatasetId}/cases/from-message/${evaluationMessageId}`, { method: 'POST' })
    setEvaluationMessageId(null)
  }
  const chooseFolderMention = (folder: DocumentFolder) => {
    const path = folderPath(folder, folders)
    const value = replaceActiveMention(input, path)
    setInput(value)
    requestAnimationFrame(() => {
      composerInput.current?.focus()
      composerInput.current?.setSelectionRange(value.length, value.length)
    })
  }

  return (
    <div className="chat-layout">
      <aside className="session-panel">
        <div className="session-heading"><div><span className="eyebrow">SESSIONS</span><h3>会话</h3></div><button title="新会话" onClick={() => void createConversation()}><Plus size={15} /></button></div>
        <div className="session-list">{conversations.map((item) => <div className={`session-item ${item.id === conversation?.id ? 'active' : ''}`} key={item.id}><button className="session-open" onClick={() => void openConversation(item)}><MessageSquareText size={14} /><span><strong>{item.title}</strong><small>{new Date(item.updated_at).toLocaleString()}</small></span></button><div className="session-actions"><button title="重命名" onClick={() => { setRenameItem(item); setRenameTitle(item.title) }}><Pencil size={12} /></button><button title="删除会话" onClick={() => setDeleteItem(item)}><Trash2 size={12} /></button></div></div>)}</div>
        {!conversations.length && <div className="session-empty">暂无会话</div>}
        <div className="session-help"><code>/new [名称]</code><span>新建会话</span><code>/clear</code><span>清空当前会话</span></div>
      </aside>
      <section className="chat-main">
        <div className="chat-view-toolbar"><span>{conversation?.active_retrieval_folder_ids.length ? `范围：${conversation.active_retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}` : '范围：全部资料'}</span><div>{Boolean(conversation?.active_retrieval_folder_ids.length) && <button onClick={() => void resetRetrievalScope()}>清除范围</button>}<button onClick={() => setRenderMarkdown((value) => !value)}>{renderMarkdown ? 'Markdown' : '纯文本'}</button></div></div>
        {commandFeedback && <div className="command-feedback"><MarkdownContent enabled text={commandFeedback} /><button type="button" aria-label="关闭命令提示" onClick={() => setCommandFeedback('')}><X size={14} /></button></div>}
        <div
          className="chat-scroll"
          ref={chatScroll}
          onScroll={() => {
            const element = chatScroll.current
            if (element) followLatest.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80
          }}
        >
          {!messages.length && <div className="chat-welcome"><span><Bot size={30} /></span><h2>从知识库开始提问</h2><p>回答会严格依据检索到的资料，并附上可追溯引用。</p><div className="prompt-suggestions">{['总结这批资料的核心内容', '有哪些值得注意的关键结论？', '比较不同文档中的相关观点'].map((text) => <button key={text} onClick={() => setInput(text)}>{text}<ArrowRight size={14} /></button>)}</div></div>}
          {messages.map((message, index) => (
            <article key={index} className={`message ${message.role}`}>
              <div className="message-avatar">{message.role === 'user' ? '你' : <Bot size={17} />}</div>
              <div className="message-body"><div className="message-label">{message.role === 'user' ? '你' : 'Local RAG'}</div><MarkdownContent enabled={message.role === 'assistant' && renderMarkdown} text={message.content || (message.status === 'failed' ? `生成失败：${message.error || '未知错误'}` : ['queued', 'running'].includes(message.status || '') ? '正在后台检索与组织答案…' : sending ? '正在提交后台任务…' : '')} />{message.role === 'user' && message.retrieval_folder_ids?.length ? <small className="message-scope">{message.scope_source === 'inherited' ? '沿用 ' : ''}{message.retrieval_folder_ids.map((id) => folders.find((item) => item.id === id)).filter(Boolean).map((item) => `@${folderPath(item!, folders)}`).join('、')}</small> : null}{message.role === 'user' && message.id && evaluationDatasets.length > 0 && <button className="message-evaluation" onClick={() => setEvaluationMessageId(message.id!)}><FlaskConical size={13} />加入评测</button>}{message.citations.length > 0 && <div className="citation-chips">{message.citations.map((citation) => <a key={`${citation.chunk_id}-${citation.index}`} href={`/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`} target="_blank" rel="noreferrer"><span>{citation.index}</span>{citation.document_name}{citation.page ? ` · 第 ${citation.page} 页` : ''}</a>)}</div>}{message.role === 'assistant' && message.locally_retryable && <button className="retry-local" onClick={() => void retryLocal(message)}>使用本地模型重试</button>}{message.role === 'assistant' && message.model_label && <small className="message-model">{message.model_label}</small>}</div>
            </article>
          ))}
          <div ref={bottom} />
        </div>
        <form className="chat-composer" onSubmit={send}><CommandMenu commands={commands} activeIndex={commandIndex} onSelect={(command) => setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : ''))} />{mentionSuggestions.length > 0 && <div className="suggestion-menu mention-menu" role="listbox">{mentionSuggestions.map((folder, index) => <button type="button" role="option" aria-selected={index === mentionIndex} className={index === mentionIndex ? 'active' : ''} key={folder.id} onMouseDown={(event) => { event.preventDefault(); chooseFolderMention(folder) }}><span className="mention-path"><Folder size={13} />@{folderPath(folder, folders)}</span><span className="mention-count">{folder.total_document_count}</span></button>)}</div>}<textarea ref={composerInput} rows={2} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (mentionSuggestions.length) { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); setMentionIndex((current) => (current + (e.key === 'ArrowDown' ? 1 : mentionSuggestions.length - 1)) % mentionSuggestions.length); return } if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) { e.preventDefault(); chooseFolderMention(mentionSuggestions[mentionIndex]); return } if (e.key === 'Escape') { e.preventDefault(); setInput(input.replace(/@([^@\n]*)$/, '')); return } } if (commands.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); setCommandIndex((current) => (current + (e.key === 'ArrowDown' ? 1 : commands.length - 1)) % commands.length); return } if (commands.length && e.key === 'Tab') { e.preventDefault(); const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } if (e.key === 'Escape') { setInput(input.startsWith('/') ? '' : input); return } if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (commands.length && !commands.some((command) => command.name === input.trim().toLowerCase())) { const command = commands[commandIndex]; setInput(command.name + (command.usage.includes('<') || command.usage.includes('[') ? ' ' : '')); return } e.currentTarget.form?.requestSubmit() } }} placeholder="提问，输入 @ 限定文件夹，或输入 / 查看命令…" /><div className="composer-toolbar"><div className="model-controls"><select ref={modelSelect} aria-label="对话模型" value={profileId} onChange={(e) => { setProfileId(e.target.value); void patchConversation({ chat_profile_id: e.target.value }) }}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} · {profile.model}</option>)}</select><span className={`thinking-select ${thinking ? 'active' : ''}`}><Brain size={13} /><select aria-label="Thinking 强度" value={thinking ? effort : 'off'} onChange={(e) => { const value = e.target.value as 'off' | 'low' | 'medium' | 'high' | 'xhigh'; const enabled = value !== 'off'; setThinking(enabled); if (enabled) setEffort(value); void patchConversation({ thinking_enabled: enabled, ...(enabled ? { thinking_effort: value } : {}) }) }}><option value="off">Thinking 关</option><option value="low">Thinking 低</option><option value="medium">Thinking 中</option><option value="high">Thinking 高</option><option value="xhigh">Thinking 极高</option></select></span><span><Database size={13} />动态证据预算</span></div><button className="send-button" disabled={sending || !input.trim() || messages.some((message) => message.role === 'assistant' && ['queued', 'running'].includes(message.status || ''))}><Send size={17} /></button></div></form>
      </section>
      <aside className="evidence-panel">
        <div className="evidence-heading"><div><span className="eyebrow">EVIDENCE</span><h3>证据与检索</h3></div><div className="evidence-actions">{trace && <span>{trace.elapsed_ms} ms</span>}<button onClick={() => setConfirmClear(true)}>清空</button></div></div>
        {trace ? <><div className="query-rewrite"><small>{trace.route === 'multi' ? `多查询 · ${trace.intent}` : `单查询 · ${trace.intent}`}</small><p>{trace.standalone_question}</p>{trace.subqueries.length > 1 && <ul>{trace.subqueries.map((query) => <li key={query}>{query}</li>)}</ul>}</div>{trace.selected_evidence.map((hit, index) => <article className="evidence-hit" key={hit.chunk_id}><span>{index + 1}</span><div><strong>{hit.document_name}</strong><p>{hit.support_text}</p><small>{hit.token_count} tokens · 重排 {hit.rerank_score?.toFixed(3)}</small><a target="_blank" rel="noreferrer" href={`/api/documents/${hit.document_id}/source${hit.page ? `#page=${hit.page}` : ''}`}>打开原始资料<ArrowRight size={12} /></a></div></article>)}</> : <div className="panel-placeholder"><Search size={26} /><p>发送问题后，这里会展示实际提供给模型的证据。</p></div>}
      </aside>
      {renameItem && <TextInputDialog title="重命名会话" value={renameTitle} onChange={setRenameTitle} onClose={() => setRenameItem(null)} onConfirm={() => void renameConversation()} />}
      {deleteItem && <ConfirmDialog title="删除会话" description={`确定删除“${deleteItem.title}”及其聊天记录？`} onClose={() => setDeleteItem(null)} onConfirm={() => void removeConversation(deleteItem)} />}
      {confirmClear && <ConfirmDialog title="清空当前会话" description="确定清空当前会话的全部消息和已继承的检索范围？" onClose={() => setConfirmClear(false)} onConfirm={() => void clearConversation()} />}
      {evaluationMessageId && <Modal title="加入评测集" onClose={() => setEvaluationMessageId(null)}><label>评测集<select value={evaluationDatasetId} onChange={(event) => setEvaluationDatasetId(event.target.value)}>{evaluationDatasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}</select></label><p>将保存该轮实际检索文件夹范围，并以草稿状态等待审核。</p><button className="primary wide" onClick={() => void addMessageToEvaluation()}>加入评测</button></Modal>}
    </div>
  )
}

