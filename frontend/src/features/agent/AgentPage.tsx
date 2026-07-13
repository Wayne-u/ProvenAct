import {
  Activity,
  ChevronDown,
  ChevronRight,
  Download,
  Folder,
  LoaderCircle,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Square,
  Trash2,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";

import { api } from "../../shared/api";
import { ConfirmDialog } from "../../shared/Dialog";
import { MarkdownContent } from "../../shared/MarkdownContent";
import { folderPath, mentionedFolderIds, mentionSearchTerm, replaceActiveMention, stripFolderMentions } from "../chat/mentions";
import type {
  AgentEvent,
  AgentTask,
  DocumentFolder,
  KnowledgeBase,
  ModelProfile,
} from "../../shared/types";

const statusNames: Record<string, string> = {
  queued: "等待",
  running: "运行中",
  paused: "已暂停",
  canceling: "正在取消",
  canceled: "已取消",
  succeeded: "已完成",
  failed: "失败",
};

const stageNames: Record<string, string> = {
  planning: "规划",
  researching: "研究",
  global_review: "全局评审",
  supplementing: "补证",
  writing: "写作",
  done: "完成",
};

const stepStatusNames: Record<string, string> = {
  pending: "等待",
  ready: "待调度",
  researching: "研究中",
  reviewing: "评审中",
  reviewing_active: "评审中",
  retrying: "补证中",
  completed: "已完成",
  insufficient: "验收未通过",
  failed: "失败",
};

function reportBody(markdown: string): string {
  return markdown.split(/^#{1,6}\s*(?:\*{1,2})?\s*(?:引用清单|可追溯引用)\s*(?:\*{1,2})?\s*$/m, 1)[0].trim();
}

function reportCitations(task: AgentTask | null) {
  if (!task?.report_markdown) return [];
  const indexes = Array.from(
    reportBody(task.report_markdown).matchAll(/\[([\d\s,，、;；]+)\]/g),
    (match) => Array.from(match[1].matchAll(/\d+/g), (value) => Number(value[0])),
  ).flat().filter((index, position, items) => index > 0 && items.indexOf(index) === position);
  return indexes
    .filter((index) => index <= task.citations.length)
    .map((index) => ({ index, source: task.citations[index - 1] }));
}

function eventDetail(event: AgentEvent): string {
  const { arguments: args, citations, elapsed_ms: elapsed, message, plan } = event.payload;
  if (args && typeof args === "object") return JSON.stringify(args, null, 2);
  if (Array.isArray(citations)) {
    const sources = citations.slice(0, 8).map((item) => {
      const citation = item as Record<string, unknown>;
      return `${citation.document_name || citation.document_id || "文档"}${citation.page ? ` · 第 ${citation.page} 页` : ""}`;
    });
    return [`耗时 ${elapsed || 0} ms`, ...sources].join("\n");
  }
  if (typeof message === "string") return message;
  if (Array.isArray(plan)) return plan.join("\n");
  if (Object.keys(event.payload).length > 0) return JSON.stringify(event.payload, null, 2);
  return "没有额外的公开执行详情。";
}

function AgentStep({ event }: { event: AgentEvent }) {
  return (
    <details className={`agent-step ${event.event_type}`}>
      <summary>
        <span className="agent-step-icon">{event.event_type === "tool_call" || event.event_type === "tool_result" ? <Activity size={12} /> : event.event_type === "error" ? "!" : "•"}</span>
        <span><strong>{event.summary}</strong><small>{new Date(event.created_at).toLocaleString()}</small></span>
        <ChevronRight className="agent-step-chevron" size={13} />
      </summary>
      <pre>{eventDetail(event)}</pre>
    </details>
  );
}

export function AgentPage({
  knowledgeBases,
}: {
  knowledgeBases: KnowledgeBase[];
}) {
  const { taskId } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [task, setTask] = useState<AgentTask | null>(null);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [profiles, setProfiles] = useState<ModelProfile[]>([]);
  const [folders, setFolders] = useState<DocumentFolder[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [form, setForm] = useState({
    knowledge_base_id: "",
    conversation_id: null as string | null,
    objective: "",
    model_profile_id: "",
    thinking_effort: "medium",
    max_parallel_agents: 2,
    max_tool_calls: 16,
    retrieval_folder_ids: [] as string[],
  });
  const [error, setError] = useState("");
  const [deleteTask, setDeleteTask] = useState<AgentTask | null>(null);
  const [stepsExpanded, setStepsExpanded] = useState(true);
  const [renderMarkdown, setRenderMarkdown] = useState(true);
  const [pollRevision, setPollRevision] = useState(0);
  const pollEpoch = useRef(0);

  const refreshTasks = useCallback(async () => {
    const items = await api<AgentTask[]>("/agent/tasks");
    setTasks(items);
    if (taskId) {
      setTask(items.find((item) => item.id === taskId) || null);
      return;
    }
    setTask(null);
    if (!location.search.includes("create=1")) {
      const active =
        items.find((item) => ["running", "canceling"].includes(item.status)) ||
        items.find((item) => item.status === "queued");
      if (active) navigate(`/agents/${active.id}`, { replace: true });
    }
  }, [location.search, navigate, taskId]);
  useEffect(() => {
    void Promise.all([
      refreshTasks(),
      api<ModelProfile[]>("/model-profiles").then((items) => {
        const chat = items.filter((item) => item.kind === "chat");
        setProfiles(chat);
        setForm((current) => ({
          ...current,
          model_profile_id:
            current.model_profile_id ||
            chat.find((item) => item.is_default)?.id ||
            "",
        }));
      }),
    ]);
  }, [refreshTasks]);
  useEffect(() => {
    if (!form.knowledge_base_id && knowledgeBases[0])
      setForm((current) => ({
        ...current,
        knowledge_base_id: knowledgeBases[0].id,
      }));
  }, [form.knowledge_base_id, knowledgeBases]);
  useEffect(() => {
    if (location.search.includes("create=1")) {
      setShowCreate(true);
      const state = location.state as { knowledgeBaseId?: string; conversationId?: string | null; folderIds?: string[] } | null;
      if (state?.knowledgeBaseId) {
        setForm((current) => ({
          ...current,
          knowledge_base_id: state.knowledgeBaseId!,
          conversation_id: state.conversationId || null,
          retrieval_folder_ids: state.folderIds || [],
        }));
      }
    }
  }, [location.search, location.state]);
  useEffect(() => {
    if (!form.knowledge_base_id) return;
    setFolders([]);
    void api<DocumentFolder[]>(`/knowledge-bases/${form.knowledge_base_id}/folders`).then(setFolders);
  }, [form.knowledge_base_id]);
  useEffect(() => {
    if (form.objective || !form.retrieval_folder_ids.length || !folders.length) return;
    const prefix = form.retrieval_folder_ids
      .map((id) => folders.find((folder) => folder.id === id))
      .filter((folder): folder is DocumentFolder => Boolean(folder))
      .map((folder) => `@${folderPath(folder, folders)}`)
      .join(" ");
    if (prefix) setForm((current) => ({ ...current, objective: `${prefix} ` }));
  }, [folders, form.objective, form.retrieval_folder_ids]);
  useEffect(() => {
    if (!taskId) {
      setEvents([]);
      return;
    }
    const epoch = ++pollEpoch.current;
    let active = true;
    const poll = async () => {
      const [latest, newEvents] = await Promise.all([
        api<AgentTask>(`/agent/tasks/${taskId}`),
        api<AgentEvent[]>(`/agent/tasks/${taskId}/events`),
      ]);
      if (active && epoch === pollEpoch.current) {
        setTask(latest);
        setEvents(newEvents);
        setTasks((items) => items.map((item) => item.id === latest.id ? latest : item));
      }
    };
    void poll();
    const timer = setInterval(() => void poll(), 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [taskId, pollRevision]);
  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    try {
      const objective = stripFolderMentions(form.objective, folders);
      if (objective.length < 8) throw new Error("研究目标去除文件夹范围后至少需要 8 个字符");
      const created = await api<AgentTask>("/agent/tasks", {
        method: "POST",
        body: JSON.stringify({
          ...form,
          objective,
          max_parallel_agents: formModel?.is_local ? 1 : form.max_parallel_agents,
        }),
      });
      setShowCreate(false);
      setForm({ ...form, conversation_id: null, objective: "", retrieval_folder_ids: [] });
      navigate(`/agents/${created.id}`);
    } catch (value) {
      setError((value as Error).message);
    }
  };
  const closeCreate = () => {
    setShowCreate(false);
    setError("");
    setForm((current) => ({ ...current, conversation_id: null, objective: "", retrieval_folder_ids: [] }));
    if (location.search.includes("create=1")) {
      navigate(location.pathname, { replace: true, state: null });
    }
  };
  const action = async (name: "pause" | "resume" | "cancel") => {
    if (!task) return;
    setTask(await api(`/agent/tasks/${task.id}/${name}`, { method: "POST" }));
  };
  const remove = async (item: AgentTask) => {
    await api(`/agent/tasks/${item.id}`, { method: "DELETE" });
    setDeleteTask(null);
    if (taskId === item.id) navigate("/agents");
    await refreshTasks();
  };
  const restart = async () => {
    if (!task) return;
    const restarted = await api<AgentTask>(`/agent/tasks/${task.id}/restart`, { method: "POST" });
    pollEpoch.current += 1;
    setTask(restarted);
    setTasks((items) => items.map((item) => item.id === restarted.id ? restarted : item));
    setEvents([]);
    setStepsExpanded(true);
    setPollRevision((value) => value + 1);
  };
  const mentionTerm = mentionSearchTerm(form.objective, folders);
  const folderSuggestions = mentionTerm !== null
    ? folders.filter((folder) => folderPath(folder, folders).toLowerCase().includes(mentionTerm.toLowerCase())).slice(0, 8)
    : [];
  const citations = reportCitations(task);
  const taskModel = profiles.find((profile) => profile.id === task?.model_profile_id);
  const formModel = profiles.find((profile) => profile.id === form.model_profile_id);

  return (
    <div className="agent-page">
      <aside className="agent-sidebar session-panel">
        <div className="agent-sidebar-head session-heading">
          <div>
            <span className="eyebrow">RESEARCH</span>
            <h3>研究 Agent</h3>
          </div>
          <button aria-label="新建研究任务" onClick={() => setShowCreate(true)}>
            <Plus size={15} />
          </button>
        </div>
        <div className="agent-task-list session-list">
          {tasks.map((item) => (
            <div
              className={`agent-task-item session-item ${item.id === taskId ? "active" : ""}`}
              key={item.id}
            >
              <button className="agent-task-open session-open" onClick={() => navigate(`/agents/${item.id}`)}>
                <Activity size={14} />
                <span>
                  <strong title={item.title}>{item.title}</strong>
                  <small>{statusNames[item.status] || item.status}</small>
                </span>
              </button>
              {!["queued", "running", "canceling"].includes(item.status) && (
                <div className="agent-task-actions session-actions">
                  <button title="删除" onClick={() => setDeleteTask(item)}><Trash2 size={12} /></button>
                </div>
              )}
            </div>
          ))}
          {!tasks.length && <p className="agent-sidebar-empty">暂无研究任务</p>}
        </div>
      </aside>
      <main className="agent-main">
        {showCreate && (
          <div
            className="modal-backdrop agent-create-backdrop"
            role="presentation"
            onMouseDown={closeCreate}
          >
            <form
              className="agent-create"
              role="dialog"
              aria-modal="true"
              aria-label="新建研究任务"
              onSubmit={create}
              onMouseDown={(event) => event.stopPropagation()}
            >
              <h3>新建研究任务</h3>
              <label>
                知识库
                <select
                  value={form.knowledge_base_id}
                  onChange={(e) => setForm({ ...form, knowledge_base_id: e.target.value, conversation_id: null, objective: stripFolderMentions(form.objective, folders), retrieval_folder_ids: [] })}
                >
                  {knowledgeBases.map((kb) => (
                    <option key={kb.id} value={kb.id}>
                      {kb.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                研究目标
                {folderSuggestions.length > 0 && <div className="suggestion-menu mention-menu agent-mentions">{folderSuggestions.map((folder) => <button type="button" key={folder.id} onClick={() => { const objective = replaceActiveMention(form.objective, folderPath(folder, folders)); setForm({ ...form, objective, retrieval_folder_ids: mentionedFolderIds(objective, folders) }) }}><span className="mention-path"><Folder size={13} />@{folderPath(folder, folders)}</span><span className="mention-count">{folder.total_document_count}</span></button>)}</div>}
                <textarea
                  autoFocus
                  value={form.objective}
                  onChange={(e) => {
                    const value = e.target.value;
                    setForm({ ...form, objective: value, retrieval_folder_ids: mentionedFolderIds(value, folders) });
                  }}
                  minLength={8}
                  required
                />
              </label>
              <div className="agent-create-options">
                <label>
                  模型
                  <select
                    value={form.model_profile_id}
                    onChange={(e) =>
                      setForm({ ...form, model_profile_id: e.target.value })
                    }
                  >
                    {profiles.map((profile) => (
                      <option key={profile.id} value={profile.id}>
                        {profile.name} · {profile.model}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Thinking
                  <select
                    value={form.thinking_effort}
                    onChange={(e) =>
                      setForm({ ...form, thinking_effort: e.target.value })
                    }
                  >
                    <option value="off">关</option>
                    <option value="low">低</option>
                    <option value="medium">中</option>
                    <option value="high">高</option>
                    <option value="xhigh">极高</option>
                  </select>
                </label>
                <label>
                  并发 Agent
                  <select
                    value={formModel?.is_local ? 1 : form.max_parallel_agents}
                    disabled={formModel?.is_local}
                    onChange={(e) => setForm({ ...form, max_parallel_agents: Number(e.target.value) })}
                  >
                    <option value={1}>1</option>
                    <option value={2}>2</option>
                    <option value={3}>3</option>
                  </select>
                  <small>{formModel?.is_local ? "本地模型固定单并发，但仍执行完整多角色流程" : "远程 API 可并行研究与评审"}</small>
                </label>
                <label>
                  工具动作上限
                  <input
                    type="number"
                    min={16}
                    max={64}
                    step={1}
                    value={form.max_tool_calls}
                    onChange={(e) => setForm({ ...form, max_tool_calls: e.target.valueAsNumber })}
                    required
                  />
                  <small>允许输入 16–64；Agent 证据充分时会提前结束</small>
                </label>
              </div>
              {error && <p className="row-error">{error}</p>}
              <div className="button-row">
                <button type="button" onClick={closeCreate}>
                  取消
                </button>
                <button className="primary">创建任务</button>
              </div>
            </form>
          </div>
        )}
        {!task && !showCreate && (
          <div className="agent-empty">
            <span><Activity size={24} /></span>
            <h3>选择或创建研究任务</h3>
            <p>Agent 会在当前知识库中自主检索、深读并生成报告。</p>
            <button className="primary" onClick={() => setShowCreate(true)}>
              <Plus size={16} />
              新建任务
            </button>
          </div>
        )}
        {task && (
          <>
            <header className="agent-header">
              <div>
                <span className="eyebrow">{statusNames[task.status]}</span>
                <h1>{task.title}</h1>
                <p>{task.objective}</p>
              </div>
              <div className="button-row">
                <button onClick={() => setRenderMarkdown((value) => !value)}>
                  {renderMarkdown ? "Markdown" : "纯文本"}
                </button>
                {task.status === "running" || task.status === "queued" ? (
                  <button onClick={() => void action("pause")}>
                    <Pause size={14} />
                    暂停
                  </button>
                ) : task.status === "paused" ? (
                  <button onClick={() => void action("resume")}>
                    <Play size={14} />
                    继续
                  </button>
                ) : null}
                {["queued", "running", "paused"].includes(task.status) && (
                  <button
                    className="danger"
                    onClick={() => void action("cancel")}
                  >
                    <Square size={13} />
                    取消
                  </button>
                )}
                {task.report_markdown && (
                  <a
                    className="button-link"
                    href={`/api/agent/tasks/${task.id}/report.md`}
                  >
                    <Download size={14} />
                    下载 Markdown
                  </a>
                )}
                {["succeeded", "failed"].includes(task.status) && (
                  <button onClick={() => void restart()}>
                    <RefreshCw size={14} />
                    重新研究
                  </button>
                )}
              </div>
            </header>
            <div className="agent-progress">
              <span>
                <i
                  style={{
                    width: `${Math.min(100, (task.tool_calls_used / task.max_tool_calls) * 100)}%`,
                  }}
                />
              </span>
              <small className="agent-progress-detail">
                <span>{stageNames[task.stage] || task.stage} · {task.current_step} · 工具 {task.tool_calls_used}/{task.max_tool_calls}</span>
                <b>{taskModel ? `${taskModel.name} · ${taskModel.model}` : task.model_profile_id} · 活跃 Agent {task.active_agent_count} / 上限 {task.max_parallel_agents}</b>
              </small>
            </div>
            <section className="agent-content">
              <div className="agent-timeline">
                <button className="agent-timeline-toggle" aria-expanded={stepsExpanded} onClick={() => setStepsExpanded((value) => !value)}>
                  <span>{stepsExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}<strong>计划与执行</strong></span>
                  <small>{events.length} 条记录</small>
                </button>
                {stepsExpanded && (
                  <div className="agent-timeline-body">
                    {task.plan_steps.length > 0 && <ol className="agent-plan-steps">{task.plan_steps.map((item) => <li className={`agent-plan-step ${item.status}`} key={item.id}><span><strong>{item.title}{item.supplemental ? " · 补证" : ""}</strong><small>{item.current_activity} · 证据片段 {item.evidence_count} · {stepStatusNames[item.status] || item.status}</small><small>验收：{item.acceptance_criteria}</small>{item.review_summary && <small className="agent-plan-review">{item.status === "completed" ? "评审" : "未通过"}：{item.review_summary}</small>}{item.missing_evidence.length > 0 && <small className="agent-plan-review">证据缺口：{item.missing_evidence.join("；")}</small>}</span>{item.depends_on.length > 0 && <em>依赖 {item.depends_on.join("、")}</em>}</li>)}</ol>}
                    {events.map((item) => <AgentStep key={item.id} event={item} />)}
                    {["queued", "running", "canceling"].includes(task.status) && (
                      <div className="agent-running"><LoaderCircle className="spin" size={15} />{task.current_step}</div>
                    )}
                  </div>
                )}
              </div>
              <div className="agent-report">
                <h3>研究报告</h3>
                {task.report_markdown ? (
                  <MarkdownContent enabled={renderMarkdown} text={reportBody(task.report_markdown)} />
                ) : (
                  <p>报告将在研究完成后显示。任务过程不会暴露内部思维链。</p>
                )}
                {citations.length > 0 && (
                  <div className="agent-citations">
                    <h4>正文引用 · {citations.length}</h4>
                    {citations.map(({ index, source }) => (
                      <a
                        key={`${source.document_id}-${source.page}-${index}`}
                        target="_blank"
                        rel="noreferrer"
                        href={`/api/documents/${source.document_id}/source${source.page ? `#page=${source.page}` : ""}`}
                      >
                        [{index}] {source.document_name}
                        {source.page ? ` · 第 ${source.page} 页` : ""}
                      </a>
                    ))}
                  </div>
                )}
                {task.error && <p className="row-error">{task.error}</p>}
              </div>
            </section>
          </>
        )}
      </main>
      {deleteTask && (
        <ConfirmDialog
          title="删除研究任务"
          description={`确定删除“${deleteTask.title}”及其报告和执行记录？`}
          onClose={() => setDeleteTask(null)}
          onConfirm={() => void remove(deleteTask)}
        />
      )}
    </div>
  );
}
