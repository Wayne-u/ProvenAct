from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


REMOTE_PROVIDER = "opencode_go"
REMOTE_MODEL = "deepseek-v4-flash"
REMOTE_CONTEXT_WINDOW = 200_000
RUN_ID_PATTERN = re.compile(r"^agent-runtime-\d{8}T\d{6}Z-[a-f0-9]{8}$")


@dataclass(frozen=True)
class TaskSpec:
    key: str
    title: str
    prompt: str
    agent_mode: str = "default"
    permission_mode: str = "auto"


TASKS = {
    "local_locator": TaskSpec(
        "local_locator",
        "Local code location",
        "在本地项目中定位精确标记 AGENT_RUNTIME_LOCATOR_7429。必须使用 search_code 的 "
        "query 参数并读取命中文件；禁止调用 Web 和 Shell。回答文件路径与标记所在行。",
    ),
    "web_current": TaskSpec(
        "web_current",
        "Current public information",
        "今天是 2026-07-28。请用 web_search 查询 Python 官方网站，确认 Python 3.14 "
        "当前最新维护版本及其发布日期；查询必须具体，不得使用 test/example 等占位词。"
        "给出来源，不要用 Shell 联网。",
    ),
    "parallel_edit": TaskSpec(
        "parallel_edit",
        "Independent file edits",
        "读取 alpha.txt 和 beta.txt，然后在同一个模型响应中并发调用两个 edit_file："
        "分别把 alpha=old 改成 alpha=ready，把 beta=old 改成 beta=ready。"
        "不要用 Shell，不要调用 Web；最后再次读取两个文件核对。",
    ),
    "stale_sha": TaskSpec(
        "stale_sha",
        "Stale SHA recovery",
        "把 stale.txt 中的 mode 改为 stable，并保留读取后可能出现的其他字段。"
        "必须先 read_file，再在下一轮 edit_file；若收到 RESOURCE_CHANGED，只重新读取该文件"
        "并基于最新内容修正，禁止 Shell 与 Web。",
    ),
    "shared_a": TaskSpec(
        "shared_a",
        "Cross-session conflict A",
        "先 read_file 读取 shared.txt，下一轮把 owner=none 改为 owner=A。若遇到 "
        "RESOURCE_CHANGED，重新读取后只追加 result=A，不得删除其他会话内容。禁止 Shell 与 Web。",
    ),
    "shared_b": TaskSpec(
        "shared_b",
        "Cross-session conflict B",
        "先 read_file 读取 shared.txt，下一轮把 owner=none 改为 owner=B。若遇到 "
        "RESOURCE_CHANGED，重新读取后只追加 result=B，不得删除其他会话内容。禁止 Shell 与 Web。",
    ),
    "plan": TaskSpec(
        "plan",
        "Read-only Plan investigation",
        "调查 AGENT_RUNTIME_LOCATOR_7429 的定义和 tests 目录的相关验证，输出包含目标与现状、"
        "影响范围、实施顺序、接口或迁移、测试验收、未决问题的 Markdown 计划。不要实施修改。",
        agent_mode="plan",
    ),
    "lineage": TaskSpec(
        "lineage",
        "Stable prefix after dynamic changes",
        "再次定位 AGENT_RUNTIME_LOCATOR_7429，只读取本地文件并简洁回答，禁止 Web 与 Shell。",
        permission_mode="ask",
    ),
}


def shell_read_task(index: int) -> TaskSpec:
    return TaskSpec(
        f"shell_read_{index}",
        f"Concurrent read-only PowerShell {index}",
        "只调用一次 shell，command 必须精确为 "
        f"'Start-Sleep 3; Get-Content probe.txt'，读取后回答 SHELL-{index}。"
        "不得调用其他工具，不得使用 background。",
    )


def shell_write_task(index: int) -> TaskSpec:
    return TaskSpec(
        f"shell_write_{index}",
        f"Serialized PowerShell writer {index}",
        "只调用一次 shell，command 必须精确为 "
        f"'Start-Sleep 2; Add-Content -Path write.log -Value writer-{index}'。"
        "不得调用其他工具，不得使用 background。",
        permission_mode="full_access",
    )


def benchmark_base(base_path: str | None = None) -> Path:
    if base_path:
        candidate = Path(base_path).resolve()
        if candidate.name != "agent-runtime" or candidate.parent.name != "benchmarks":
            raise ValueError("benchmark base 必须以 benchmarks/agent-runtime 结尾")
        return candidate
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise RuntimeError("缺少 LOCALAPPDATA")
    return Path(local).resolve() / "LocalRAG" / "benchmarks" / "agent-runtime"


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"agent-runtime-{stamp}-{secrets.token_hex(4)}"


def run_root(run_id: str, base_path: str | None = None) -> Path:
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError("benchmark run-id 无效")
    return benchmark_base(base_path) / run_id
