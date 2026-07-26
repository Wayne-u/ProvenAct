from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.context.models import ContextArtifact, ContextGeneration
from app.features.chat.context.state import ContextState, SourceText
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.persistence.models import Conversation
from app.runtime.tools.artifacts import artifact_metadata, resolve_artifact


CODE_REVERT_CORRECTION = "工作区源码已回退，相关验证结果已失效"
CONTEXT_REVERT_CORRECTION = "上下文已回退但工作区保持当前状态；下一轮必须重新读取受影响文件"
_CORRECTION_PREFIXES = (CODE_REVERT_CORRECTION, CONTEXT_REVERT_CORRECTION)


def _workspace_path_key(root: str, value: str) -> str:
    path = Path(value)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(Path(root).resolve())
        except ValueError as exc:
            raise RuntimeError("read_file 审计路径位于运行工作区之外") from exc
    return path.as_posix().strip("/").casefold()


def _completed_read_paths(session: Session, run: ConversationRun) -> set[str]:
    executions = session.scalars(
        select(ToolExecution).where(
            ToolExecution.run_id == run.id,
            ToolExecution.tool_name == "read_file",
            ToolExecution.status == "completed",
        )
    )
    paths: set[str] = set()
    for execution in executions:
        result = json.loads(execution.result_json)
        if not isinstance(result, dict):
            raise RuntimeError("read_file 执行审计结果格式无效")
        data = result.get("data")
        storage_key = result.get("artifact_path")
        if storage_key:
            artifact = session.scalar(
                select(ContextArtifact).where(
                    ContextArtifact.conversation_id == run.conversation_id,
                    ContextArtifact.run_id == run.id,
                    ContextArtifact.storage_key == storage_key,
                )
            )
            if not artifact or artifact_metadata(storage_key, artifact.media_type)[:2] != (
                artifact.sha256,
                artifact.byte_count,
            ):
                raise RuntimeError("read_file Artifact 审计校验失败")
            data = json.loads(resolve_artifact(storage_key).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("path"), str):
            raise RuntimeError("read_file 执行审计缺少有效 path")
        paths.add(_workspace_path_key(run.workspace_root, data["path"]))
    return paths


def _stable_prefix(state: ContextState, generation: ContextGeneration) -> str:
    stable = json.dumps(
        {
            "state": state.model_dump(exclude_none=True),
            "rollup": json.loads(generation.rollup_json),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def complete_workspace_reread(session: Session, run: ConversationRun) -> bool:
    conversation = session.get(Conversation, run.conversation_id)
    generation = (
        session.get(ContextGeneration, conversation.current_generation_id) if conversation else None
    )
    if not conversation or not generation:
        raise RuntimeError("工作区重读缺少当前 Generation")
    state = ContextState.model_validate_json(generation.current_state_json)
    if not state.workspace_reread_required:
        return False
    if generation.id != run.generation_id or generation.branch_id != run.branch_id:
        raise RuntimeError("工作区重读完成时运行上下文已变化")

    required = {
        _workspace_path_key(run.workspace_root, path) for path in state.workspace_reread_paths
    }
    read_paths = _completed_read_paths(session, run)
    missing = sorted(required - read_paths)
    if missing:
        raise RuntimeError("回退后的受影响文件尚未全部重读：" + "、".join(missing))

    state.workspace_reread_required = False
    state.workspace_reread_paths = []
    state.open_issues = [
        item for item in state.open_issues if not item.text.startswith(_CORRECTION_PREFIXES)
    ]
    state.verification.pending = [
        item
        for item in state.verification.pending
        if not item.text.startswith(_CORRECTION_PREFIXES)
    ]
    state.key_findings.append(SourceText(text="回退后的受影响文件已重新读取"))
    generation.current_state_json = state.model_dump_json(exclude_none=True)
    generation.stable_prefix_hash = _stable_prefix(state, generation)
    conversation.context_revision += 1
    return True
