import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentPage } from "../features/agent/AgentPage";
import { api } from "../shared/api";
import type { AgentTask, KnowledgeBase } from "../shared/types";

vi.mock("../shared/api", () => ({ api: vi.fn() }));

const task: AgentTask = {
  id: "running-task",
  knowledge_base_id: "kb-1",
  conversation_id: null,
  model_profile_id: "model-1",
  title: "无线网络时间同步研究",
  objective: "研究无线网络时间同步方法",
  status: "running",
  stage: "researching",
  thinking_effort: "medium",
  max_parallel_agents: 1,
  active_agent_count: 1,
  max_tool_calls: 16,
  max_minutes: 20,
  tool_calls_used: 2,
  review_round: 0,
  input_tokens: 1200,
  output_tokens: 300,
  current_step: "检索文献",
  plan: ["检索相关文献"],
  plan_steps: [{
    id: "step-id-1",
    key: "step_1",
    title: "检索相关文献",
    depends_on: [],
    acceptance_criteria: "获得可引用的文献证据",
    status: "researching",
    supplemental: false,
    review_round: 0,
    evidence_count: 1,
    current_activity: "检索文献",
    review_summary: null,
    missing_evidence: [],
    error: null,
  }],
  report_markdown: "",
  citations: [],
  error: null,
  retrieval_folder_ids: [],
  created_at: "2026-07-12T00:00:00Z",
  updated_at: "2026-07-12T00:00:00Z",
};

const knowledgeBase: KnowledgeBase = {
  id: "kb-1",
  name: "测试知识库",
  description: "",
  embedding_profile_id: "embedding-1",
  planner_profile_id: null,
  local_fallback_profile_id: null,
  evidence_threshold: 0.35,
  created_at: task.created_at,
  updated_at: task.updated_at,
};

describe("AgentPage", () => {
  afterEach(() => vi.clearAllMocks());

  it("restores a running task and can collapse its execution steps", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/agent/tasks") return [task];
      if (path === "/model-profiles") return [{ id: "model-1", name: "本地研究模型", kind: "chat", provider: "ollama", base_url: "http://localhost:11434/v1", model: "qwen3.5:4b-rag", dimensions: null, is_default: true, is_local: true, has_api_key: false, created_at: task.created_at }];
      if (path.endsWith("/events")) {
        return [{ id: "event-1", sequence: 1, event_type: "tool_call", summary: "调用检索工具", payload: {}, created_at: task.updated_at }];
      }
      if (path === `/agent/tasks/${task.id}`) return task;
      throw new Error(`Unexpected API call: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/agents"]}>
        <Routes>
          <Route path="/agents/:taskId?" element={<AgentPage knowledgeBases={[]} />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("button", { name: "暂停" })).toBeInTheDocument();
    expect(await screen.findByText(/本地研究模型 · qwen3\.5:4b-rag/)).toBeInTheDocument();
    expect(await screen.findByText("调用检索工具")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /计划与执行/ }));
    expect(screen.queryByText("调用检索工具")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "新建研究任务" }));
    const dialog = screen.getByRole("dialog", { name: "新建研究任务" });
    expect(dialog).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: task.title })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog", { name: "新建研究任务" })).not.toBeInTheDocument();
  });

  it("shows the acceptance basis and missing evidence for a rejected step", async () => {
    const reviewed = {
      ...task,
      plan_steps: [{
        ...task.plan_steps[0],
        status: "insufficient" as const,
        review_summary: "证据只有定性描述，未形成量化对比",
        missing_evidence: ["同步精度数据", "能耗数据"],
      }],
    };
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/agent/tasks") return [reviewed];
      if (path === "/model-profiles") return [];
      if (path === `/agent/tasks/${task.id}`) return reviewed;
      if (path === `/agent/tasks/${task.id}/events`) return [];
      throw new Error(`Unexpected API call: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={[`/agents/${task.id}`]}>
        <Routes>
          <Route path="/agents/:taskId?" element={<AgentPage knowledgeBases={[]} />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("验收：获得可引用的文献证据")).toBeInTheDocument();
    expect(screen.getByText("未通过：证据只有定性描述，未形成量化对比")).toBeInTheDocument();
    expect(screen.getByText("证据缺口：同步精度数据；能耗数据")).toBeInTheDocument();
  });

  it("inherits chat folder scope and submits a clean agent objective", async () => {
    let submitted: Record<string, unknown> | null = null;
    const created = {
      ...task,
      id: "created-task",
      conversation_id: "conversation-1",
      objective: "比较不同同步协议",
      status: "queued",
      retrieval_folder_ids: ["folder-1"],
    };
    vi.mocked(api).mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/agent/tasks" && init?.method === "POST") {
        submitted = JSON.parse(String(init.body));
        return created;
      }
      if (path === "/agent/tasks") return submitted ? [created] : [];
      if (path === "/model-profiles") return [{ id: "model-1", name: "研究模型", kind: "chat", provider: "ollama", base_url: "http://localhost:11434/v1", model: "qwen3.5:4b-rag", dimensions: null, is_default: true, is_local: true, has_api_key: false, created_at: task.created_at }];
      if (path === "/knowledge-bases/kb-1/folders") return [{ id: "folder-1", knowledge_base_id: "kb-1", parent_id: null, name: "资料", source_kind: "manual", external_key: null, is_system: false, direct_document_count: 1, total_document_count: 1 }];
      if (path === "/agent/tasks/created-task") return created;
      if (path === "/agent/tasks/created-task/events") return [];
      throw new Error(`Unexpected API call: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={[{ pathname: "/agents", search: "?create=1", state: { knowledgeBaseId: "kb-1", conversationId: "conversation-1", folderIds: ["folder-1"] } }]}>
        <Routes>
          <Route path="/agents/:taskId?" element={<AgentPage knowledgeBases={[knowledgeBase]} />} />
        </Routes>
      </MemoryRouter>,
    );

    const dialog = await screen.findByRole("dialog", { name: "新建研究任务" });
    expect(dialog.querySelectorAll(".agent-create-options > label")).toHaveLength(4);
    const objective = within(dialog).getByRole("textbox", { name: "研究目标" });
    const toolLimit = within(dialog).getByRole("spinbutton", { name: /工具动作上限/ });
    await waitFor(() => expect(objective).toHaveValue("@资料 "));
    expect(toolLimit).toHaveValue(16);
    fireEvent.change(objective, { target: { value: "@资料 比较不同同步协议" } });
    fireEvent.change(toolLimit, { target: { value: "64" } });
    fireEvent.click(screen.getByRole("button", { name: "创建任务" }));

    await waitFor(() => expect(submitted).not.toBeNull());
    expect(submitted).toMatchObject({
      knowledge_base_id: "kb-1",
      conversation_id: "conversation-1",
      objective: "比较不同同步协议",
      max_tool_calls: 64,
      retrieval_folder_ids: ["folder-1"],
    });
  });

  it("shows only report citations and restarts from empty research state", async () => {
    const completed: AgentTask = {
      ...task,
      status: "succeeded",
      stage: "done",
      current_step: "研究报告已完成",
      report_markdown: "# 报告\n\n正文引用第一和第三项[1, 3]。\n\n## 引用清单\n\n旧清单",
      citations: [
        { document_id: "doc-1", document_name: "未使用一", page: 1 },
        { document_id: "doc-2", document_name: "未使用二", page: 2 },
        { document_id: "doc-3", document_name: "正文来源", page: 3 },
      ],
    };
    const restarted: AgentTask = {
      ...completed,
      status: "queued",
      stage: "planning",
      current_step: "等待重新规划",
      tool_calls_used: 0,
      plan: [],
      plan_steps: [],
      report_markdown: "",
      citations: [],
    };
    let didRestart = false;
    vi.mocked(api).mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === `/agent/tasks/${task.id}/restart` && init?.method === "POST") {
        didRestart = true;
        return restarted;
      }
      if (path === "/agent/tasks") return [didRestart ? restarted : completed];
      if (path === "/model-profiles") return [];
      if (path === `/agent/tasks/${task.id}`) return didRestart ? restarted : completed;
      if (path === `/agent/tasks/${task.id}/events`) {
        return didRestart ? [] : [{ id: "old-event", sequence: 1, event_type: "report", summary: "旧研究记录", payload: {}, created_at: task.updated_at }];
      }
      throw new Error(`Unexpected API call: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={[`/agents/${task.id}`]}>
        <Routes>
          <Route path="/agents/:taskId?" element={<AgentPage knowledgeBases={[]} />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("link", { name: /\[1\] 未使用一/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /\[3\] 正文来源/ })).toBeInTheDocument();
    expect(screen.queryByText(/未使用二/)).not.toBeInTheDocument();
    expect(await screen.findByText("旧研究记录")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重新研究" }));

    await waitFor(() => expect(didRestart).toBe(true));
    await waitFor(() => expect(screen.queryByText("旧研究记录")).not.toBeInTheDocument());
    expect(screen.getByText("报告将在研究完成后显示。任务过程不会暴露内部思维链。")).toBeInTheDocument();
  });
});
