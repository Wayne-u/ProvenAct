import { CircleAlert, LoaderCircle } from 'lucide-react'
import type { KnowledgeBase } from '../../shared/types'
import { ragUnavailableMessage } from './capability'

export function RagStatusNotice({ kb }: { kb: KnowledgeBase }) {
  if (kb.retrieval_available) return null
  const warming = ['starting', 'warming_embedding', 'warming_reranker'].includes(kb.rag_state)
  return (
    <div className="rag-status-notice" role="status">
      {warming ? <LoaderCircle className="spin" size={15} /> : <CircleAlert size={15} />}
      <span>{ragUnavailableMessage(kb)}</span>
    </div>
  )
}
