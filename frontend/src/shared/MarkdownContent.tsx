import { isValidElement, type ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { MermaidDiagram } from './MermaidDiagram'

function MarkdownPre({ children }: { children?: ReactNode }) {
  const child = Array.isArray(children) ? children[0] : children
  if (isValidElement<{ className?: string; children?: ReactNode }>(child)
    && child.props.className?.split(' ').includes('language-mermaid')) {
    return <MermaidDiagram chart={String(child.props.children).replace(/\n$/, '')} />
  }
  return <pre>{children}</pre>
}

export function MarkdownContent({ text, enabled }: { text: string; enabled: boolean }) {
  if (!enabled) return <div className="answer-text">{text}</div>
  return (
    <div className="answer-text markdown-content">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ pre: MarkdownPre }}>{text}</ReactMarkdown>
    </div>
  )
}
