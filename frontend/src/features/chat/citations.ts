import type { EvidenceReference } from '../../shared/types'

export function citationKey(citation: EvidenceReference) {
  if (citation.source_type === 'code') {
    return `code:${citation.workspace_id}:${citation.path}:${citation.locator}:${citation.content_hash}`
  }
  if (citation.source_type === 'web') return `web:${citation.url}:${citation.content_hash}:${citation.locator || ''}`
  return `document:${citation.document_id}:${citation.chunk_id}:${citation.locator || citation.page || citation.section || ''}`
}

export function citationGroupKey(citation: EvidenceReference) {
  if (citation.source_type === 'code') {
    return `code:${citation.workspace_id}:${citation.path}:${citation.locator}:${citation.content_hash}`
  }
  if (citation.source_type === 'web') return `web:${citation.url}:${citation.content_hash}`
  return `document:${citation.document_id}:${citation.page || citation.section || citation.locator || ''}`
}

export function citationLabel(citation: EvidenceReference) {
  if (citation.source_type === 'code') {
    return `${citation.path || '代码'}${citation.locator ? ` · ${citation.locator}` : ''}`
  }
  if (citation.source_type === 'web') return `${citation.domain || '网页'} · ${citation.title || citation.url || '来源'}`
  const source = citation.source_deleted ? '来源已删除' : citation.knowledge_base_name
  return `${source ? `${source} · ` : ''}${citation.document_name || '文档'}${citation.page ? ` · 第 ${citation.page} 页` : ''}`
}

export function citationHref(citation: EvidenceReference) {
  if (citation.source_type === 'web') return citation.url || null
  if (citation.source_type === 'code' || !citation.document_id || citation.source_deleted) return null
  return `/api/documents/${citation.document_id}/source${citation.page ? `#page=${citation.page}` : ''}`
}
