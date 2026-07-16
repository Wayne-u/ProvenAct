import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../shared/api'
import type {
  Document,
  DocumentFolder,
  DocumentList,
  DocumentTag,
  Job,
} from '../../shared/types'
import { DOCUMENT_BATCH_SIZE, type TrashedFolder } from './documentLibraryModel'

interface DocumentLibraryFilters {
  activeTagId: string | null
  knowledgeBaseId: string
  search: string
  selectedFolderId: string | null
  trashView: boolean
}

interface DocumentLibraryDataOptions extends DocumentLibraryFilters {
  reportError: (message: string) => void
}

function documentQuery(options: DocumentLibraryFilters, offset: number): URLSearchParams {
  const query = new URLSearchParams({
    offset: String(offset),
    limit: String(options.trashView ? 500 : DOCUMENT_BATCH_SIZE),
  })
  if (options.selectedFolderId && !options.trashView) query.set('folder_id', options.selectedFolderId)
  if (options.search.trim()) query.set('search', options.search.trim())
  if (options.activeTagId && !options.trashView) query.set('tag_id', options.activeTagId)
  if (options.trashView) query.set('trash', 'true')
  return query
}

function filterKey(options: DocumentLibraryFilters): string {
  return JSON.stringify([
    options.knowledgeBaseId,
    options.selectedFolderId,
    options.trashView,
    options.search.trim(),
    options.activeTagId,
  ])
}

export function useDocumentLibraryData(options: DocumentLibraryDataOptions) {
  const {
    activeTagId,
    knowledgeBaseId,
    reportError,
    search,
    selectedFolderId,
    trashView,
  } = options
  const requestOptions = useMemo<DocumentLibraryFilters>(() => ({
    activeTagId,
    knowledgeBaseId,
    search,
    selectedFolderId,
    trashView,
  }), [activeTagId, knowledgeBaseId, search, selectedFolderId, trashView])
  const [documents, setDocuments] = useState<Document[]>([])
  const [documentTotal, setDocumentTotal] = useState(0)
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [tags, setTags] = useState<DocumentTag[]>([])
  const [trashedFolders, setTrashedFolders] = useState<TrashedFolder[]>([])
  const [loadingMore, setLoadingMore] = useState(false)
  const currentFilterKey = filterKey(requestOptions)
  const filterKeyRef = useRef(currentFilterKey)
  const documentsRef = useRef<Document[]>([])
  const documentTotalRef = useRef(0)
  const dataVersionRef = useRef(0)
  const refreshRequestRef = useRef(0)
  const loadMoreRequestRef = useRef(0)
  const loadingMoreRef = useRef(false)
  const refreshRef = useRef<(() => Promise<void>) | null>(null)
  const reportErrorRef = useRef(reportError)
  useEffect(() => { filterKeyRef.current = currentFilterKey }, [currentFilterKey])
  useEffect(() => { reportErrorRef.current = reportError }, [reportError])

  const refresh = useCallback(async () => {
    const requestId = ++refreshRequestRef.current
    const requestFilterKey = currentFilterKey
    const query = documentQuery(requestOptions, 0)
    let response: [DocumentList, DocumentFolder[], Job[], DocumentTag[], TrashedFolder[]]
    try {
      response = await Promise.all([
        api<DocumentList>(`/knowledge-bases/${knowledgeBaseId}/documents?${query}`),
        api<DocumentFolder[]>(`/knowledge-bases/${knowledgeBaseId}/folders`),
        api<Job[]>(`/jobs?knowledge_base_id=${knowledgeBaseId}`),
        api<DocumentTag[]>(`/knowledge-bases/${knowledgeBaseId}/tags`),
        trashView
          ? api<TrashedFolder[]>(`/knowledge-bases/${knowledgeBaseId}/trash/folders`)
          : Promise.resolve([]),
      ])
    } catch (reason) {
      if (requestId !== refreshRequestRef.current || requestFilterKey !== filterKeyRef.current) return
      throw reason
    }
    if (requestId !== refreshRequestRef.current || requestFilterKey !== filterKeyRef.current) return
    const [docs, folderData, currentJobs, tagData, trashFolderData] = response
    documentsRef.current = docs.items
    documentTotalRef.current = docs.total
    dataVersionRef.current += 1
    setDocuments(docs.items)
    setDocumentTotal(docs.total)
    setFolders(folderData)
    setJobs(currentJobs)
    setTags(tagData)
    setTrashedFolders(trashFolderData)
  }, [currentFilterKey, knowledgeBaseId, requestOptions, trashView])
  useEffect(() => { refreshRef.current = refresh }, [refresh])

  useEffect(() => {
    loadMoreRequestRef.current += 1
    loadingMoreRef.current = false
    documentsRef.current = []
    documentTotalRef.current = 0
    setDocuments([])
    setDocumentTotal(0)
    setLoadingMore(false)
    void refresh().catch((reason: Error) => reportError(reason.message))
  }, [currentFilterKey, refresh, reportError])

  useEffect(() => {
    const events = new EventSource(`/api/jobs/events?knowledge_base_id=${encodeURIComponent(knowledgeBaseId)}`)
    const update = (event: MessageEvent) => {
      try {
        setJobs(JSON.parse(event.data) as Job[])
      } catch (reason) {
        reportErrorRef.current((reason as Error).message)
        return
      }
      const currentRefresh = refreshRef.current
      if (currentRefresh) void currentRefresh().catch((reason: Error) => reportErrorRef.current(reason.message))
    }
    events.addEventListener('jobs', update as EventListener)
    return () => events.close()
  }, [knowledgeBaseId])

  const loadMore = useCallback(async () => {
    if (loadingMoreRef.current || documentsRef.current.length >= documentTotalRef.current) return
    const requestId = ++loadMoreRequestRef.current
    const requestFilterKey = currentFilterKey
    const requestDataVersion = dataVersionRef.current
    const offset = documentsRef.current.length
    loadingMoreRef.current = true
    setLoadingMore(true)
    try {
      const next = await api<DocumentList>(
        `/knowledge-bases/${knowledgeBaseId}/documents?${documentQuery(requestOptions, offset)}`,
      )
      if (
        requestId !== loadMoreRequestRef.current
        || requestFilterKey !== filterKeyRef.current
        || requestDataVersion !== dataVersionRef.current
        || offset !== documentsRef.current.length
      ) return
      const combined = [...documentsRef.current, ...next.items]
      documentsRef.current = combined
      documentTotalRef.current = next.total
      dataVersionRef.current += 1
      setDocuments(combined)
      setDocumentTotal(next.total)
    } catch (reason) {
      if (requestId === loadMoreRequestRef.current) reportError((reason as Error).message)
    } finally {
      if (requestId === loadMoreRequestRef.current) {
        loadingMoreRef.current = false
        setLoadingMore(false)
      }
    }
  }, [currentFilterKey, knowledgeBaseId, reportError, requestOptions])

  return {
    documentTotal,
    documents,
    folders,
    jobs,
    loadMore,
    loadingMore,
    refresh,
    tags,
    trashedFolders,
  }
}
