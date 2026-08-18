import { isValidElement, memo, type ReactNode } from 'react'
import { marked } from 'marked'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import 'katex/dist/katex.min.css'
import { MermaidDiagram } from './MermaidDiagram'

function MarkdownPre({ children }: { children?: ReactNode }) {
  const child = Array.isArray(children) ? children[0] : children
  if (isValidElement<{ className?: string; children?: ReactNode }>(child)
    && child.props.className?.split(' ').includes('language-mermaid')) {
    return <MermaidDiagram chart={String(child.props.children).replace(/\n$/, '')} />
  }
  return <pre>{children}</pre>
}

const remarkPlugins = [remarkGfm, remarkMath]
const rehypePlugins = [rehypeKatex]
const components = { pre: MarkdownPre }

const MarkdownBody = memo(function MarkdownBody({ text }: { text: string }) {
  return <ReactMarkdown remarkPlugins={remarkPlugins} rehypePlugins={rehypePlugins} components={components}>{text}</ReactMarkdown>
})

export function MarkdownContent({ text, enabled }: { text: string; enabled: boolean }) {
  if (!enabled) return <div className="answer-text">{text}</div>
  return (
    <div className="answer-text markdown-content">
      <MarkdownBody text={text} />
    </div>
  )
}

export function StreamingMarkdownContent({ text }: { text: string }) {
  const tokens = marked.lexer(text, { gfm: true })
  let lastContent = tokens.length - 1
  while (lastContent >= 0 && tokens[lastContent]?.type === 'space') lastContent -= 1
  const stable = tokens.slice(0, Math.max(0, lastContent)).map((token) => token.raw).join('')
  const pending = text.slice(stable.length)
  return (
    <div className="answer-text markdown-content">
      {stable && <MarkdownBody text={stable} />}
      {pending && <MarkdownBody text={pending} />}
    </div>
  )
}
