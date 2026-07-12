import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export function MarkdownContent({ text, enabled }: { text: string; enabled: boolean }) {
  if (!enabled) return <div className="answer-text">{text}</div>;
  return (
    <div className="answer-text markdown-content">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}
