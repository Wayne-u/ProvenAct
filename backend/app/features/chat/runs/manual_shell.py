from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.features.chat.context.models import ContextArtifact
from app.features.chat.context.tail import ContextTail, TailGroup, tail_token_count
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.projects.locking import claim_project_write as claim_project
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, utcnow
from app.runtime.context import serialized_tokens
from app.runtime.execution.shell_executor import PowerShellExecutor, ShellExecutionResult
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.artifacts import artifact_metadata, render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.workspace.paths import Workspace

from ..scope import ScopeError, resolve_run_scope
from .events import add_event
from .lifecycle import append_run_messages
from .locking import claim_run_project_write
from .models import ConversationRun, ToolExecution


MANUAL_SHELL_CALL_ID = "manual-shell"
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ANSI_SEQUENCE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


def _display_text(value: str) -> str:
    return _CONTROL_CHARACTERS.sub("", _ANSI_SEQUENCE.sub("", value)).replace("\r\n", "\n")


def _bounded_display(value: str, limit: int = 32_000) -> str:
    if len(value) <= limit:
        return value
    half = (limit - 40) // 2
    return f"{value[:half]}\n… {len(value) - half * 2} 个字符已省略 …\n{value[-half:]}"


def _display_output(result: ShellExecutionResult) -> str:
    parts = []
    if result.stdout_tail.strip():
        parts.append(_display_text(result.stdout_tail).rstrip())
    if result.stderr_tail.strip():
        parts.append(f"stderr\n{_display_text(result.stderr_tail).rstrip()}")
    if result.truncated:
        parts.append("… 输出已截断，完整内容可通过工具记录读取")
    return _bounded_display("\n\n".join(parts)) if parts else "（命令没有输出）"


def create_manual_shell_run(
    session: Session,
    conversation: Conversation,
    command: str,
) -> ConversationRun:
    if conversation.archived_at is not None:
        raise ScopeError(409, "conversation_archived", "对话已归档，请先恢复")
    project = claim_project(session, conversation.project_id)
    if not project or project.archived_at is not None:
        raise ScopeError(404, "project_not_found", "项目不存在")
    profile = session.get(ModelProfile, conversation.chat_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise ValueError("对话模型配置无效")
    branch_id = conversation.current_branch_id
    generation_id = conversation.current_generation_id
    if not branch_id or not generation_id:
        raise RuntimeError("会话上下文尚未初始化")
    context_revision = conversation.context_revision
    next_seq = conversation.next_message_seq
    resolved = resolve_run_scope(session, conversation.project_id, [])
    user_message = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq,
        role="user",
        content=f"!{command}",
    )
    assistant = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq + 1,
        role="assistant",
        content="",
        model_label="User Shell · PowerShell",
        status="queued",
    )
    session.add_all((user_message, assistant))
    session.flush()
    run = ConversationRun(
        run_kind="manual_shell",
        conversation_id=conversation.id,
        branch_id=branch_id,
        generation_id=generation_id,
        initial_generation_id=generation_id,
        user_message_id=user_message.id,
        assistant_message_id=assistant.id,
        model_profile_id=profile.id,
        thinking_effort="off",
        permission_mode="full_access",
        agent_mode=conversation.agent_mode,
        scope_json=resolved.snapshot.model_dump_json(),
        workspace_root=str(resolved.workspace.root),
        max_tool_calls=0,
        current_activity="等待执行 Shell 命令",
    )
    session.add(run)
    session.flush()
    add_event(session, run.id, "accepted", "Shell 命令已加入队列", status="queued")
    if conversation.title == "新对话":
        conversation.title = f"!{command}"[:32]
    conversation.updated_at = utcnow()
    append_run_messages(
        session,
        conversation,
        run,
        user_message,
        assistant,
        context_revision=context_revision,
        next_seq=next_seq,
    )
    return run


def _tail(
    command: str,
    projection: str,
    execution: ToolExecution,
) -> ContextTail:
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": MANUAL_SHELL_CALL_ID,
                "type": "function",
                "function": {
                    "name": "shell",
                    "arguments": json.dumps(
                        {"command": command, "cwd": "."},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            }
        ],
    }
    tool_result = {
        "role": "tool",
        "tool_call_id": MANUAL_SHELL_CALL_ID,
        "content": projection,
    }
    group = TailGroup(
        seq=1,
        assistant=assistant,
        results=[tool_result],
        kind="execution",
        tool_names=["shell"],
        token_count=serialized_tokens([assistant, tool_result]),
        execution_ids=[execution.id],
        artifact_execution_ids=[execution.id],
    )
    return ContextTail(groups=[group])


async def process_manual_shell_run(run_id: str) -> None:
    with SessionLocal() as session:
        if not claim_run_project_write(session, run_id):
            raise RuntimeError("Shell 运行所属项目不可用")
        run = session.get(ConversationRun, run_id)
        user_message = session.get(Message, run.user_message_id) if run else None
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or run.run_kind != "manual_shell" or not user_message or not assistant:
            raise RuntimeError("手动 Shell 运行数据无效")
        if run.status != "queued":
            return
        command = user_message.content.removeprefix("!")
        run.status = "running"
        run.stage = "shell"
        run.current_activity = "正在运行 Shell 命令"
        run.started_at = utcnow()
        assistant.status = "running"
        execution = ToolExecution(
            id=tool_execution_id(run.id, MANUAL_SHELL_CALL_ID),
            run_id=run.id,
            call_id=MANUAL_SHELL_CALL_ID,
            tool_name="shell",
            effect="mutating",
            side_effect_started=True,
            arguments_json=tool_argument_audit_json(
                {"command": command, "cwd": ".", "timeout_seconds": None},
                [
                    {"label": "命令", "value": command},
                    {"label": "工作目录", "value": "."},
                    {"label": "超时", "value": "无限制"},
                ],
            ),
            status="running",
        )
        session.add(execution)
        session.flush()
        add_event(
            session,
            run.id,
            "manual_shell_started",
            "User Shell",
            status="running",
            tool_execution_id=execution.id,
        )
        workspace = Workspace.reopen(run.workspace_root)
        session.commit()

    preview = ""

    async def progress(channel: str, text: str) -> None:
        nonlocal preview
        marker = "" if channel == "stdout" else "\nstderr\n"
        preview = (preview + marker + _display_text(text))[-16_000:]
        with SessionLocal() as session:
            add_event(
                session,
                run_id,
                "manual_shell_progress",
                "User Shell",
                status="running",
                detail=preview,
                tool_execution_id=tool_execution_id(run_id, MANUAL_SHELL_CALL_ID),
            )
            session.commit()

    async with ShellOutputCapture(
        run_id,
        MANUAL_SHELL_CALL_ID,
        progress_sink=progress,
    ) as capture:
        result = await PowerShellExecutor().run_user_command(
            workspace,
            command,
            output_sink=capture.write,
        )
        artifact_path = capture.artifact_path

    media_type = "text/plain; charset=utf-8"
    sha256, byte_count, artifact_tokens = artifact_metadata(artifact_path, media_type)
    execution_id = tool_execution_id(run_id, MANUAL_SHELL_CALL_ID)
    summary = f"Shell 命令退出码 {result.exit_code}"
    payload = {
        "exit_code": result.exit_code,
        "stdout": result.stdout_tail,
        "stderr": result.stderr_tail,
        "elapsed_ms": result.elapsed_ms,
        "truncated": result.truncated,
        "execution_id": execution_id,
        "continuation": {
            "tool": "read_tool_output",
            "arguments": {
                "execution_id": execution_id,
                "offset": 0,
                "max_chars": get_settings().agent_tool_output_page_chars,
            },
        },
    }
    projection = render_tool_payload(
        payload,
        summary=summary,
        artifact_path=artifact_path,
        max_tokens=12_000,
        artifact_preview_chars=8_000,
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        execution = session.get(ToolExecution, execution_id)
        if not run or not assistant or not execution:
            raise RuntimeError("Shell 运行完成时审计数据不存在")
        tail = _tail(command, projection, execution)
        execution.status = "completed"
        execution.result_json = json.dumps(
            {
                "display_name": "User Shell",
                "summary": summary,
                "fields": [
                    {"label": "退出码", "value": str(result.exit_code)},
                    {"label": "耗时", "value": f"{result.elapsed_ms / 1000:.1f} 秒"},
                ],
                "is_error": False,
                "artifact_path": artifact_path,
                "artifact_media_type": media_type,
                "artifact_byte_count": byte_count,
                "data": {"exit_code": result.exit_code, "truncated": result.truncated},
            },
            ensure_ascii=False,
        )
        execution.elapsed_ms = result.elapsed_ms
        execution.finished_at = utcnow()
        session.add(
            ContextArtifact(
                conversation_id=run.conversation_id,
                run_id=run.id,
                kind="tool_result",
                storage_key=artifact_path,
                sha256=sha256,
                byte_count=byte_count,
                token_count=artifact_tokens,
                media_type=media_type,
            )
        )
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = summary
        run.context_tail_json = tail.model_dump_json()
        run.context_tail_tokens = tail_token_count(tail)
        run.finished_at = utcnow()
        assistant.content = f"用户主动执行的 {summary}。"
        assistant.status = "succeeded"
        add_event(
            session,
            run.id,
            "manual_shell_finished",
            summary,
            status="succeeded" if result.exit_code == 0 else "failed",
            detail=_display_output(result),
            tool_execution_id=execution.id,
        )
        add_event(session, run.id, "done", "Shell 命令完成")
        session.commit()
