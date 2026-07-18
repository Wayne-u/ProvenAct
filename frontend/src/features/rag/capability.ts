import type { KnowledgeBase } from '../../shared/types'

const reasons: Record<string, string> = {
  rag_disabled: 'RAG 已关闭，普通聊天仍可使用。',
  embedding_not_configured: '当前知识库未绑定 Embedding，普通聊天仍可使用。',
  embedding_invalid: '当前知识库的 Embedding 配置无效，普通聊天仍可使用。',
  embedding_disabled: '当前知识库绑定的 Embedding 已禁用，普通聊天仍可使用。',
  rag_starting: 'RAG 正在后台预热，普通聊天已可使用。',
  rag_failed: 'RAG 当前不可用，普通聊天仍可使用。',
}

export function ragUnavailableMessage(kb: KnowledgeBase) {
  return reasons[kb.retrieval_unavailable_reason || ''] || '知识检索当前不可用，普通聊天仍可使用。'
}
