import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentPage } from "../features/agent/AgentPage";
import { api } from "../shared/api";
import type { AgentTask } from "../shared/types";

vi.mock("../shared/api", () => ({ api: vi.fn() }));

const task: AgentTask = {
  id: "running-task",
  knowledge_base_id: "kb-1",
  conversation_id: null,
  model_profile_id: "model-1",
  title: "无线网络时间同步研究",
  objective: "研究无线网络时间同步方法",
  status: "running",
  thinking_effort: "medium",
  max_tool_calls: 16,
  max_steps: 12,
  max_minutes: 20,
  tool_calls_used: 2,
  step_count: 2,
  input_tokens: 1200,
  output_tokens: 300,
  current_step: "检索文献",
  plan: ["检索相关文献"],
  report_markdown: "",
  citations: [],
  error: null,
  retrieval_folder_ids: [],
  model_chain: ["model-1"],
  locally_retryable: false,
  failure_stage: null,
  created_at: "2026-07-12T00:00:00Z",
  updated_at: "2026-07-12T00:00:00Z",
};

describe("AgentPage", () => {
  afterEach(() => vi.clearAllMocks());

  it("restores a running task and can collapse its execution steps", async () => {
    vi.mocked(api).mockImplementation(async (path: string) => {
      if (path === "/agent/tasks") return [task];
      if (path === "/model-profiles") return [{ id: "model-1", name: "本地研究模型", kind: "chat", provider: "ollama", base_url: "http://localhost:11434/v1", model: "qwen3.5:4b-rag", dimensions: null, is_default: true, has_api_key: false, created_at: task.created_at }];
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
    expect(await screen.findByText("本地研究模型 · qwen3.5:4b-rag")).toBeInTheDocument();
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
});
