import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.projects.models import Project
from app.features.tools.tool_output import ReadToolOutputInput, read_tool_output
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.tools.artifacts import (
    artifact_metadata,
    persist_binary_tool_output,
    persist_large_tool_output,
)
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.errors import ToolFailure
from tests.context_test_utils import activate_conversation, message_pair


def test_tool_output_page_uses_context_sized_default():
    value = ReadToolOutputInput(execution_id="x")
    assert value.max_chars == get_settings().agent_tool_output_page_chars


def _runs(tmp_path: Path) -> tuple[str, str, str, str]:
    init_database()
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"tool-output-{uuid4()}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="tool-output",
        )
        project = Project(
            name=f"tool-output-{uuid4()}",
            root_path=str(tmp_path),
            root_key=str(tmp_path).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(
            conversation, "source", assistant_content="complete"
        )
        session.add_all([user, assistant])
        session.flush()
        source = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(tmp_path),
            status="succeeded",
        )
        session.add(source)
        session.flush()
        execution = ToolExecution(
            run_id=source.id,
            call_id="large-output",
            tool_name="search_code",
            status="completed",
        )
        session.add(execution)
        session.flush()
        storage_key = persist_large_tool_output(
            source.id,
            execution.call_id,
            {"content": "0123456789" * 1_000},
            threshold_tokens=1,
        )
        execution.result_json = json.dumps({"artifact_path": storage_key})
        sha256, byte_count, tokens = artifact_metadata(storage_key)
        session.add(
            ContextArtifact(
                conversation_id=conversation.id,
                run_id=source.id,
                kind="tool_result",
                storage_key=storage_key,
                sha256=sha256,
                byte_count=byte_count,
                token_count=tokens,
            )
        )
        current_user, current_assistant = message_pair(
            conversation, "continue", assistant_status="running", start_seq=3
        )
        session.add_all([current_user, current_assistant])
        session.flush()
        current = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=current_user.id,
            assistant_message_id=current_assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(tmp_path),
            status="running",
        )
        session.add(current)
        session.commit()
        return current.id, execution.id, storage_key, conversation.id


@pytest.mark.asyncio
async def test_read_tool_output_pages_and_verifies_artifact(tmp_path: Path):
    current_id, execution_id, storage_key, _conversation_id = _runs(tmp_path)
    result = await read_tool_output(
        ToolContext(current_id),
        ReadToolOutputInput(execution_id=execution_id, offset=10, max_chars=40),
    )
    assert result.data["offset"] == 10
    assert result.data["next_offset"] == 50
    assert result.data["complete"] is False

    from app.core.config import get_settings

    (get_settings().context_artifact_dir / storage_key).write_text(
        "corrupt", encoding="utf-8"
    )
    with pytest.raises(ToolFailure, match="校验失败"):
        await read_tool_output(
            ToolContext(current_id),
            ReadToolOutputInput(execution_id=execution_id),
        )


@pytest.mark.asyncio
async def test_read_tool_output_pages_persisted_inline_result(tmp_path: Path):
    current_run_id, execution_id, _artifact_path, _conversation_id = _runs(tmp_path)
    with SessionLocal() as session:
        execution = session.get(ToolExecution, execution_id)
        execution.result_json = json.dumps(
            {"summary": "完整工具结果"}, ensure_ascii=False
        )
        session.commit()

    result = await read_tool_output(
        ToolContext(current_run_id),
        ReadToolOutputInput(execution_id=execution_id, max_chars=64),
    )

    assert result.data["content"]
    assert json.loads(result.data["content"])["summary"] == "完整工具结果"
    assert result.data["complete"] is True


@pytest.mark.asyncio
async def test_read_tool_output_rejects_other_conversation(tmp_path: Path):
    _current_id, execution_id, _storage_key, _conversation_id = _runs(tmp_path)
    with SessionLocal() as session:
        source = session.get(ToolExecution, execution_id)
        source_run = session.get(ConversationRun, source.run_id)
        profile = session.get(ModelProfile, source_run.model_profile_id)
        project = session.scalar(
            select(Project).where(Project.root_key == str(tmp_path).casefold())
        )
        other = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, other)
        user, assistant = message_pair(other, "other", assistant_status="running")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=other.id,
            branch_id=other.current_branch_id,
            generation_id=other.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(tmp_path),
            status="running",
        )
        session.add(run)
        session.commit()
        other_run_id = run.id
    with pytest.raises(ToolFailure, match="不属于当前会话分支"):
        await read_tool_output(
            ToolContext(other_run_id),
            ReadToolOutputInput(execution_id=execution_id),
        )


@pytest.mark.asyncio
async def test_read_tool_output_rejects_binary_artifact_with_media_type(tmp_path: Path):
    current_id, execution_id, _storage_key, conversation_id = _runs(tmp_path)
    with SessionLocal() as session:
        execution = session.get(ToolExecution, execution_id)
        storage_key = persist_binary_tool_output(
            execution.run_id,
            "binary-pdf",
            b"%PDF-binary",
            suffix=".pdf",
        )
        sha256, byte_count, tokens = artifact_metadata(storage_key, "application/pdf")
        execution.result_json = json.dumps({"artifact_path": storage_key})
        session.add(
            ContextArtifact(
                conversation_id=conversation_id,
                run_id=execution.run_id,
                kind="tool_result",
                storage_key=storage_key,
                sha256=sha256,
                byte_count=byte_count,
                token_count=tokens,
                media_type="application/pdf",
            )
        )
        session.commit()
    with pytest.raises(ToolFailure, match="二进制文件"):
        await read_tool_output(
            ToolContext(current_id),
            ReadToolOutputInput(execution_id=execution_id),
        )
