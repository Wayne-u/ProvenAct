import { type FormEvent, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, api } from '../../shared/api'
import type {
  DirectoryImportPreview,
  Job,
  ZoteroCollection,
  ZoteroSyncResult,
} from '../../shared/types'

interface DocumentImportsOptions {
  knowledgeBaseId: string
  jobs: Job[]
  selectedFolderId: string | null
  retrievalDisabled: boolean
  retrievalDisabledReason: string
  refresh: () => Promise<void>
  reportError: (message: string) => void
  reportNotice: (message: string) => void
}

export function useDocumentImports({
  knowledgeBaseId,
  jobs,
  selectedFolderId,
  retrievalDisabled,
  retrievalDisabledReason,
  refresh,
  reportError,
  reportNotice,
}: DocumentImportsOptions) {
  const [uploadSubmitting, setUploadSubmitting] = useState(false)
  const [uploadJobIds, setUploadJobIds] = useState<string[]>([])
  const [cancelingUpload, setCancelingUpload] = useState(false)
  const [importingWeb, setImportingWeb] = useState(false)
  const [syncingZotero, setSyncingZotero] = useState(false)
  const [zoteroCollections, setZoteroCollections] = useState<ZoteroCollection[] | null>(null)
  const [selectedCollections, setSelectedCollections] = useState<string[]>([])
  const [url, setUrl] = useState('')
  const [importPreview, setImportPreview] = useState<DirectoryImportPreview | null>(null)
  const [cancelingDirectoryImport, setCancelingDirectoryImport] = useState(false)
  const [pendingUpload, setPendingUpload] = useState<File[] | null>(null)
  const zoteroAbort = useRef<AbortController | null>(null)
  const [cancelingZotero, setCancelingZotero] = useState(false)
  const trackedUploadJobs = useMemo(
    () => uploadJobIds.map((id) => jobs.find((job) => job.id === id)),
    [jobs, uploadJobIds],
  )
  const uploadCancelable = uploadJobIds.length > 0 && trackedUploadJobs.some((job) => (
    !job || ['queued', 'running', 'canceling'].includes(job.status)
  ))
  const uploadCancelPending = cancelingUpload
    || trackedUploadJobs.some((job) => job?.status === 'canceling')

  useEffect(() => {
    if (!uploadJobIds.length || trackedUploadJobs.some((job) => !job)) return
    if (trackedUploadJobs.every((job) => !['queued', 'running', 'canceling'].includes(job!.status))) {
      setUploadJobIds([])
      setCancelingUpload(false)
    }
  }, [trackedUploadJobs, uploadJobIds.length])

  const upload = async (input: FileList | File[] | null, conflictMode = 'ask') => {
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    const files = input ? Array.from(input) : []
    if (!files.length) return
    setUploadSubmitting(true)
    reportError('')
    setUploadJobIds([])
    const form = new FormData()
    files.forEach((file) => {
      form.append('files', file, file.name)
      form.append('relative_paths', file.name)
    })
    if (selectedFolderId) form.append('folder_id', selectedFolderId)
    form.append('conflict_mode', conflictMode)
    try {
      const jobs = await api<Job[]>(`/knowledge-bases/${knowledgeBaseId}/documents`, {
        method: 'POST',
        body: form,
      })
      setUploadJobIds(jobs.map((job) => job.id))
      setPendingUpload(null)
      await refresh()
    } catch (value) {
      if (value instanceof ApiError && value.status === 409) setPendingUpload(files)
      else reportError((value as Error).message)
    } finally {
      setUploadSubmitting(false)
    }
  }

  const previewDirectory = async (files: FileList | null) => {
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    if (!files?.length) return
    setUploadSubmitting(true)
    reportError('')
    const form = new FormData()
    Array.from(files).forEach((file) => {
      form.append('files', file, file.name)
      form.append('relative_paths', file.webkitRelativePath || file.name)
    })
    if (selectedFolderId) form.append('folder_id', selectedFolderId)
    try {
      setImportPreview(await api<DirectoryImportPreview>(
        `/knowledge-bases/${knowledgeBaseId}/directory-imports/preview`,
        { method: 'POST', body: form },
      ))
    } catch (value) {
      reportError((value as Error).message)
    } finally {
      setUploadSubmitting(false)
    }
  }

  const applyDirectoryImport = async () => {
    if (!importPreview) return
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    try {
      await api(`/directory-imports/${importPreview.id}/apply`, { method: 'POST' })
      setImportPreview(null)
      await refresh()
    } catch (value) {
      reportError((value as Error).message)
    }
  }

  const cancelDirectoryImport = async () => {
    if (!importPreview || cancelingDirectoryImport) return
    setCancelingDirectoryImport(true)
    reportError('')
    try {
      await api(`/directory-imports/${importPreview.id}`, { method: 'DELETE' })
      setImportPreview(null)
    } catch (value) {
      reportError((value as Error).message)
    } finally {
      setCancelingDirectoryImport(false)
    }
  }

  const cancelUpload = async () => {
    if (!uploadJobIds.length || cancelingUpload) return
    const cancelableIds = uploadJobIds.filter((id) => {
      const job = jobs.find((item) => item.id === id)
      return !job || ['queued', 'running'].includes(job.status)
    })
    if (!cancelableIds.length) return
    setCancelingUpload(true)
    reportError('')
    try {
      await Promise.all(cancelableIds.map((id) => api(`/jobs/${id}/cancel`, { method: 'POST' })))
      await refresh()
    } catch (value) {
      reportError((value as Error).message)
    } finally {
      setCancelingUpload(false)
    }
  }

  const importUrl = async (event: FormEvent) => {
    event.preventDefault()
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    setImportingWeb(true)
    reportError('')
    try {
      await api(`/knowledge-bases/${knowledgeBaseId}/sources/web`, {
        method: 'POST',
        body: JSON.stringify({ url, folder_id: selectedFolderId }),
      })
      setUrl('')
      await refresh()
    } catch (value) {
      reportError((value as Error).message)
    } finally {
      setImportingWeb(false)
    }
  }

  const openZotero = async () => {
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    try {
      setZoteroCollections(await api<ZoteroCollection[]>('/sources/zotero/collections'))
    } catch (value) {
      reportError((value as Error).message)
    }
  }

  const syncZotero = async () => {
    if (retrievalDisabled) {
      reportError(retrievalDisabledReason)
      return
    }
    setSyncingZotero(true)
    reportError('')
    const controller = new AbortController()
    zoteroAbort.current = controller
    try {
      const result = await api<ZoteroSyncResult>(`/knowledge-bases/${knowledgeBaseId}/sources/zotero`, {
        method: 'POST',
        body: JSON.stringify({ collection_keys: selectedCollections, include_unfiled: false }),
        signal: controller.signal,
      })
      reportNotice(`扫描 ${result.total}：新增 ${result.imported}，更新 ${result.updated}，重新归类 ${result.reclassified}，未变化 ${result.unchanged}`)
      setZoteroCollections(null)
      setSelectedCollections([])
      await refresh()
    } catch (value) {
      if ((value as Error).name !== 'AbortError') reportError((value as Error).message)
    } finally {
      if (zoteroAbort.current === controller) {
        setSyncingZotero(false)
        zoteroAbort.current = null
      }
    }
  }

  const cancelZotero = async () => {
    if (!syncingZotero || cancelingZotero) return
    setCancelingZotero(true)
    reportError('')
    try {
      await api(`/knowledge-bases/${knowledgeBaseId}/sources/zotero/cancel`, { method: 'POST' })
      zoteroAbort.current?.abort()
      zoteroAbort.current = null
      setSyncingZotero(false)
    } catch (value) {
      reportError((value as Error).message)
    } finally {
      setCancelingZotero(false)
    }
  }

  return {
    applyDirectoryImport,
    cancelingDirectoryImport,
    cancelingZotero,
    cancelDirectoryImport,
    cancelUpload,
    cancelZotero,
    importPreview,
    importingWeb,
    importUrl,
    openZotero,
    pendingUpload,
    previewDirectory,
    selectedCollections,
    setPendingUpload,
    setSelectedCollections,
    setUrl,
    setZoteroCollections,
    syncingZotero,
    syncZotero,
    upload,
    uploadCancelable,
    uploadCancelPending,
    uploadSubmitting,
    url,
    zoteroCollections,
  }
}
