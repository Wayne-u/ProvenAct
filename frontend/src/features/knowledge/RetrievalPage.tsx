import { Check, Database, FileSearch, Folder, LoaderCircle, Plus, Search } from 'lucide-react'
import { type FormEvent, useEffect, useState } from 'react'
import { ErrorNote, PageHeader } from '../../app/AppPrimitives'
import { api } from '../../shared/api'
import type { DocumentFolder, DocumentTag, RetrievalTrace } from '../../shared/types'
import { folderPath } from '../chat/mentions'
import { useCurrentKnowledgeBase } from './currentKnowledgeBase'
import { RetrievalTraceResults } from './RetrievalTraceResults'

export function RetrievalPage() {
  const knowledgeBase = useCurrentKnowledgeBase()
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [folderIds, setFolderIds] = useState<string[]>([])
  const [tags, setTags] = useState<DocumentTag[]>([])
  const [tagIds, setTagIds] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [trace, setTrace] = useState<RetrievalTrace | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    void Promise.all([
      api<DocumentFolder[]>(`/knowledge-bases/${knowledgeBase.id}/folders`),
      api<DocumentTag[]>(`/knowledge-bases/${knowledgeBase.id}/tags`),
    ])
      .then(([folderData, tagData]) => {
        setFolders(folderData)
        setTags(tagData)
      })
      .catch((value: Error) => setError(value.message))
  }, [knowledgeBase.id])

  const run = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      setTrace(await api<RetrievalTrace>('/retrieval/debug', {
        method: 'POST',
        body: JSON.stringify({
          knowledge_base_id: knowledgeBase.id,
          query,
          retrieval_folder_ids: folderIds,
          retrieval_tag_ids: tagIds,
        }),
      }))
    } catch (value) {
      setError((value as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="page knowledge-tool-page">
      <PageHeader eyebrow="RETRIEVAL LAB" title="检索调试" description={`只在“${knowledgeBase.name}”中验证问题改写、候选召回和实际入模证据。`} />
      <form className="search-console knowledge-retrieval-console" onSubmit={run}>
        <label className="retrieval-control retrieval-query">
          <span>检索问题</span>
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="例如：动态网络下 TPSN 的局限是什么？" required />
        </label>
        <button className="primary retrieval-run" title={!knowledgeBase.retrieval_available ? knowledgeBase.retrieval_unavailable_reason || 'RAG 当前不可用' : undefined} disabled={busy || !knowledgeBase.retrieval_available}>
          {busy ? <LoaderCircle className="spin" size={17} /> : <Search size={17} />}
          运行检索
        </button>
        <fieldset className="retrieval-scope retrieval-folder-list">
          <legend>文件夹范围 · {folderIds.length ? `已选择 ${folderIds.length} 个` : '全部资料'}</legend>
          <button type="button" className={!folderIds.length ? 'active' : ''} onClick={() => setFolderIds([])}>
            <Database size={14} /><span>全部资料</span>
          </button>
          {folders.map((folder) => {
            const selected = folderIds.includes(folder.id)
            return (
              <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={folder.id} onClick={() => setFolderIds((items) => selected ? items.filter((id) => id !== folder.id) : [...items, folder.id])}>
                {selected ? <Check size={14} /> : <Folder size={14} />}
                <span>@{folderPath(folder, folders)}</span><small>{folder.total_document_count}</small>
              </button>
            )
          })}
        </fieldset>
        {tags.length > 0 && (
          <fieldset className="retrieval-scope retrieval-folder-list">
            <legend>标签范围 · {tagIds.length ? `已选择 ${tagIds.length} 个` : '不限标签'}</legend>
            {tags.map((tag) => {
              const selected = tagIds.includes(tag.id)
              return (
                <button type="button" aria-pressed={selected} className={selected ? 'active' : ''} key={tag.id} onClick={() => setTagIds((items) => selected ? items.filter((id) => id !== tag.id) : [...items, tag.id])}>
                  {selected ? <Check size={14} /> : <Plus size={14} />}
                  <span>#{tag.name}</span><small>{tag.document_count}</small>
                </button>
              )
            })}
          </fieldset>
        )}
        <p className="retrieval-guide">文件夹和标签同时选择时取交集。候选内容用于检查召回与排序；实际入模证据才会提供给回答模型。</p>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}
      {trace ? <RetrievalTraceResults trace={trace} /> : (
        <div className="blank-canvas"><FileSearch size={34} /><h3>尚未运行检索</h3><p>运行后可分别展开候选内容和实际入模证据，定位召回、排序或证据预算问题。</p></div>
      )}
    </div>
  )
}
