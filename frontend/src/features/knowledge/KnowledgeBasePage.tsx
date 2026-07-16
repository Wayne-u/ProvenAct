import { Database, FileSearch, FlaskConical } from 'lucide-react'
import { NavLink, Outlet, useParams } from 'react-router-dom'
import { ErrorNote, Loading } from '../../app/AppPrimitives'
import { useApp } from '../../app/AppContext'
import { DocumentsPanel } from '../documents/DocumentsPanel'
import { RagStatusNotice } from '../rag/RagStatusNotice'
import type { KnowledgeBaseOutletContext } from './currentKnowledgeBase'
import { useCurrentKnowledgeBase } from './currentKnowledgeBase'

export function KnowledgeBasePage() {
  const { kbId = '' } = useParams()
  const { knowledgeBases, knowledgeBasesLoadState } = useApp()
  const knowledgeBase = knowledgeBases.find((item) => item.id === kbId)

  if (knowledgeBasesLoadState.status === 'loading') return <Loading label="正在读取知识库" />
  if (knowledgeBasesLoadState.status === 'error') {
    return <div className="page"><div className="blank-canvas"><Database size={34} /><h3>无法读取知识库</h3><ErrorNote>{knowledgeBasesLoadState.message}</ErrorNote></div></div>
  }
  if (!knowledgeBase) {
    return <div className="page"><div className="blank-canvas"><Database size={34} /><h3>知识库不存在</h3><p>该知识库可能已被删除，请返回知识库列表重新选择。</p></div></div>
  }

  const basePath = `/knowledge-bases/${knowledgeBase.id}`
  return (
    <div className="workspace-page knowledge-workspace">
      <header className="workspace-topbar knowledge-topbar">
        <div>
          <span className="kb-avatar small">{knowledgeBase.name.slice(0, 1)}</span>
          <div>
            <strong>{knowledgeBase.name}</strong>
            <small>{knowledgeBase.description || '本地知识库'}</small>
          </div>
        </div>
        <nav className="knowledge-tabs" aria-label="知识库功能">
          <NavLink to={`${basePath}/documents`}><Database size={15} />资料</NavLink>
          <NavLink to={`${basePath}/retrieval`}><FileSearch size={15} />检索调试</NavLink>
          <NavLink to={`${basePath}/evaluations`}><FlaskConical size={15} />评测</NavLink>
        </nav>
      </header>
      <RagStatusNotice kb={knowledgeBase} />
      <div className="knowledge-content">
        <Outlet key={knowledgeBase.id} context={{ knowledgeBase } satisfies KnowledgeBaseOutletContext} />
      </div>
    </div>
  )
}

export function KnowledgeDocumentsPage() {
  return <DocumentsPanel kb={useCurrentKnowledgeBase()} />
}
