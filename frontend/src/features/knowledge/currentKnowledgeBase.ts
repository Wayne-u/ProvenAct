import { useOutletContext } from 'react-router-dom'
import type { KnowledgeBase } from '../../shared/types'

export interface KnowledgeBaseOutletContext {
  knowledgeBase: KnowledgeBase
}

export function useCurrentKnowledgeBase(): KnowledgeBase {
  return useOutletContext<KnowledgeBaseOutletContext>().knowledgeBase
}
