import { ArrowRight, ChevronDown } from 'lucide-react'
import type { ReactNode } from 'react'
import type { RetrievalTrace } from '../../shared/types'

function TraceSection({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return (
    <details className="trace-section" open>
      <summary>
        <span><strong>{title}</strong><small>{count} 项</small></span>
        <ChevronDown size={16} />
      </summary>
      <div className="trace-list">{children}</div>
    </details>
  )
}

export function RetrievalTraceResults({ trace }: { trace: RetrievalTrace }) {
  return (
    <section className="trace-results">
      <div className="trace-summary">
        <div><small>原始问题</small><p>{trace.original_query}</p></div>
        <ArrowRight size={18} />
        <div><small>{trace.route} · {trace.intent}</small><p>{trace.standalone_question}</p></div>
        <span>{trace.elapsed_ms} ms</span>
      </div>
      <TraceSection title="候选内容" count={trace.candidates.length}>
        {trace.candidates.map((hit, index) => (
          <article className="trace-item" key={hit.chunk_id}>
            <header>
              <span className="trace-index">{index + 1}</span>
              <div><strong>{hit.document_name}</strong><small>{hit.heading_path || hit.locator || '未标注位置'}</small></div>
              <b>{hit.rerank_score?.toFixed(3) ?? '—'}</b>
            </header>
            <p>{hit.text}</p>
            <footer>
              <span>向量 {hit.vector_rank ? `#${hit.vector_rank}` : '—'}</span>
              <span>全文 {hit.fts_rank ? `#${hit.fts_rank}` : '—'}</span>
              <span>RRF {hit.rrf_score.toFixed(4)}</span>
            </footer>
          </article>
        ))}
      </TraceSection>
      <TraceSection title="实际入模证据" count={trace.selected_evidence.length}>
        {trace.selected_evidence.map((item, index) => (
          <article className="trace-item selected" key={item.chunk_id}>
            <header>
              <span className="trace-index">{index + 1}</span>
              <div><strong>{item.document_name}</strong><small>{item.heading_path || item.locator || '未标注位置'}</small></div>
              <b>{item.token_count} tokens</b>
            </header>
            <p>{item.support_text}</p>
            <footer><span>重排 {item.rerank_score?.toFixed(3) ?? '—'}</span><span>文档证据</span></footer>
          </article>
        ))}
      </TraceSection>
    </section>
  )
}
