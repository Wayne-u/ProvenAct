from __future__ import annotations

from uuid import UUID, uuid5


_EXECUTION_NAMESPACE = UUID("a5fd779e-e8bf-4e8e-a471-980116a89370")


def tool_execution_id(run_id: str, call_id: str) -> str:
    if not run_id or not call_id:
        raise ValueError("工具执行 ID 需要非空 Run ID 和 Call ID")
    return str(uuid5(_EXECUTION_NAMESPACE, f"{run_id}\0{call_id}"))
