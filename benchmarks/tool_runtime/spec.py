from __future__ import annotations

import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path


MODEL_PROVIDER = "opencode_go"
MODEL_NAME = "deepseek-v4-flash"
MODEL_CONTEXT_WINDOW = 200_000
THINKING_EFFORT = "high"
RUN_ID_PATTERN = re.compile(r"^tool-runtime-\d{8}T\d{6}Z-[a-f0-9]{8}$")

NORMAL_PROMPT = """请完成这个小型库存项目的真实修复。

先调用 inspect_repository。下一批必须在同一个响应中提交两个相互独立的 read_file，
分别读取 README.md 和 src/inventory.py，让服务端并发执行；不要用 shell 代替读取。
然后读取相关测试，修复 total_cost 忽略 quantity 的问题，使用 edit_file 修改，不传
sha256。修改后必须以 shell 的 background=true 运行
python -m unittest discover -s tests -v，再用返回的真实 task_id 调用 task_status，直到
任务成功并核对测试输出。不要调用 Web，不要使用 test/example 等占位探针。验证完成后
简洁说明结果。"""

CONFLICT_PROMPT = """把 config.txt 中的 mode 改为 stable，并保留读取后可能由其他进程
新增的所有字段。必须先 read_file，拿到结果后再在下一批 edit_file；如果收到
RESOURCE_CHANGED，重新读取当前文件并基于新内容完成修改。最后再次 read_file 核对。
不要调用 shell 或 Web，不要覆盖并发写入的字段。"""


def benchmark_base(base_path: str | None = None) -> Path:
    if base_path:
        candidate = Path(base_path).resolve()
        if candidate.name != "tool-runtime" or candidate.parent.name != "benchmarks":
            raise ValueError("benchmark base 必须以 benchmarks/tool-runtime 结尾")
        return candidate
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise RuntimeError("缺少 LOCALAPPDATA")
    return Path(local).resolve() / "LocalRAG" / "benchmarks" / "tool-runtime"


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"tool-runtime-{stamp}-{secrets.token_hex(4)}"


def run_root(run_id: str, base_path: str | None = None) -> Path:
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError("benchmark run-id 无效")
    return benchmark_base(base_path) / run_id
