import { useEffect, useMemo, useState } from 'react'
import { browseProject } from '../../shared/api'
import type { DocumentFolder, KnowledgeBase, Project } from '../../shared/types'
import { activeMention, folderPath, type MentionOption } from './mentions'

function workspaceParent(term: string): string | null {
  if (term && term !== '项目' && !term.startsWith('项目/')) return null
  const relative = term.slice('项目/'.length).replace(/\\/g, '/')
  const separator = relative.lastIndexOf('/')
  return separator < 0 ? '.' : relative.slice(0, separator) || '.'
}

export function useMentionOptions(
  project: Project,
  knowledgeBases: KnowledgeBase[],
  folders: DocumentFolder[],
  input: string,
): { options: MentionOption[]; error: string } {
  const [workspaceOptions, setWorkspaceOptions] = useState<MentionOption[]>([])
  const [error, setError] = useState('')
  const mentionTerm = activeMention(input)?.term

  useEffect(() => {
    const parent = mentionTerm === undefined ? null : workspaceParent(mentionTerm)
    if (parent === null) { setWorkspaceOptions([]); setError(''); return }
    let current = true
    setError('')
    void browseProject(project.id, parent).then((listing) => {
      if (!current) return
      setWorkspaceOptions(listing.directories.map((directory) => ({
        key: `workspace:${directory.path}`,
        label: `项目/${directory.path.replace(/\\/g, '/')}`,
        group: '项目文件夹',
        detail: '项目内目录',
        reference: { kind: 'workspace_path', path: directory.path },
      })))
    }).catch((reason) => {
      if (current) { setWorkspaceOptions([]); setError((reason as Error).message) }
    })
    return () => { current = false }
  }, [mentionTerm, project.id])

  const knowledgeOptions = useMemo(() => project.knowledge_bases.flatMap((mounted) => {
    const knowledgeBase = knowledgeBases.find((item) => item.id === mounted.id)
    if (!knowledgeBase?.retrieval_available) return []
    const knowledgeFolders = folders.filter((item) => item.knowledge_base_id === mounted.id)
    return [
      {
        key: `knowledge-base:${mounted.id}`,
        label: `知识库/${mounted.name}`,
        group: '知识库' as const,
        detail: '整个知识库',
        reference: { kind: 'knowledge_base' as const, knowledge_base_id: mounted.id },
      },
      ...knowledgeFolders.map((folder): MentionOption => ({
        key: `knowledge-folder:${mounted.id}:${folder.id}`,
        label: `知识库/${mounted.name}/${folderPath(folder, knowledgeFolders)}`,
        group: '知识库文件夹',
        detail: `${folder.total_document_count} 份资料`,
        reference: {
          kind: 'knowledge_folder',
          knowledge_base_id: mounted.id,
          folder_id: folder.id,
        },
      })),
    ]
  }), [folders, knowledgeBases, project.knowledge_bases])

  return { options: [...workspaceOptions, ...knowledgeOptions], error }
}
