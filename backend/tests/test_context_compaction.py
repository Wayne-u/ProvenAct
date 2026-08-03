import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.features.chat.context.pressure import ContextPressure
from app.features.chat.context.compaction import maintain_context
from app.features.chat.context.compaction import compaction_watermarks
from app.features.chat.context.compaction_commit import ContextCompactionError
from app.features.chat.context.models import (
    ContextFact,
    ContextGeneration,
    ContextSegment,
    ModelCallUsage,
)
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.runs.tool_session import store_call_usages
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace
from app.runtime.tools.state import ToolLoopState
from app.runtime.context import stable_prefix_hash


def _conversation_with_turns(tmp_path: Path, count: int = 8) -> tuple[str, list[str]]:
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        project = Project(
            name=f"compact-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        generation = initialize_conversation_context(session, conversation)
        message_ids: list[str] = []
        for turn in range(count):
            user = Message(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                seq=turn * 2 + 1,
                role="user",
                content=f"需求 {turn}",
            )
            assistant = Message(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                seq=turn * 2 + 2,
                role="assistant",
                content=f"结果 {turn}",
                status="succeeded",
            )
            session.add_all([user, assistant])
            session.flush()
            message_ids.extend([user.id, assistant.id])
            session.add(
                ConversationRun(
                    conversation_id=conversation.id,
                    branch_id=conversation.current_branch_id,
                    generation_id=generation.id,
                    user_message_id=user.id,
                    assistant_message_id=assistant.id,
                    status="succeeded",
                    stage="done",
                    model_profile_id=profile.id,
                    scope_json=RunScopeSnapshot().model_dump_json(),
                    workspace_root=project.root_path,
                )
            )
        generation.raw_tail_message_ids_json = json.dumps(message_ids)
        conversation.next_message_seq = count * 2 + 1
        session.commit()
        return conversation.id, message_ids


def _pressure(ratio: float) -> ContextPressure:
    return ContextPressure(
        input_budget=100_000,
        input_tokens=round(100_000 * ratio),
        fixed_tokens=1_000,
        semantic_tokens=0,
        conversation_context_tokens=round(100_000 * ratio) - 1_000,
        ratio=ratio,
    )


def _valid_compaction_decision(source_message_id: str) -> dict:
    output = {
        "current_state": {"version": 1, "goal": "完成上下文引擎"},
        "rollup": {
            "summary": "已完成早期需求分析",
            "source_message_ids": [source_message_id],
        },
        "facts": [],
    }
    return {
        "tool_calls": [
            {
                "function": {
                    "name": "commit_context",
                    "arguments": json.dumps(
                        {"payload_json": json.dumps(output, ensure_ascii=False)},
                        ensure_ascii=False,
                    ),
                }
            }
        ]
    }


def test_compaction_watermarks_use_fixed_reserve_and_capped_target():
    assert compaction_watermarks(162_000) == (142_000, 48_000)
    assert compaction_watermarks(216_320) == (196_320, 48_000)


@pytest.mark.parametrize("used_ratio", [0.50, 0.60, 0.79])
@pytest.mark.asyncio
async def test_auto_cleanup_does_not_summarize_below_compaction_watermark(
    monkeypatch, tmp_path: Path, used_ratio: float
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: _pressure(used_ratio),
    )

    async def unexpected_call(*_args, **_kwargs):
        raise AssertionError("remaining input above the 20K reserve must not compact")

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        unexpected_call,
    )
    result = await maintain_context(
        conversation_id,
        current_content="继续",
        references=[],
    )

    assert result.status == "not_needed"
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 1
        assert json.loads(generation.raw_tail_message_ids_json) == message_ids


@pytest.mark.asyncio
async def test_semantic_compaction_creates_generation_and_preserves_raw_messages(
    monkeypatch, tmp_path: Path
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    with SessionLocal() as session:
        run = session.scalar(
            select(ConversationRun)
            .where(ConversationRun.conversation_id == conversation_id)
            .order_by(ConversationRun.created_at)
        )
        session.add(
            ToolExecution(
                run_id=run.id,
                call_id="verified",
                tool_name="shell",
                status="completed",
                result_json=json.dumps(
                    {
                        "data": {
                            "command": "pytest -q",
                            "exit_code": 0,
                            "stdout_tail": "2 passed",
                            "stderr_tail": "",
                        }
                    }
                ),
            )
        )
        session.commit()
    pressures = iter((_pressure(0.90), _pressure(0.2)))
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: next(pressures),
    )
    eligible_source = message_ids[0]

    async def compact(_self, _messages, tools, **_kwargs):
        assert "只能调用一次 commit_context" in _messages[0]["content"]
        assert "历史工具 Receipt" not in _messages[1]["content"]
        assert tools[0]["function"]["name"] == "commit_context"
        assert tools[0]["function"]["parameters"]["required"] == ["payload_json"]
        assert "source_message_ids" in json.dumps(tools, ensure_ascii=False)
        assert _kwargs["max_tokens"] == 12_000
        output = {
            "current_state": {
                "version": 1,
                "goal": "完成上下文引擎",
            },
            "rollup": {
                "summary": "已完成早期需求分析",
                "source_message_ids": [eligible_source],
            },
            "facts": [
                {
                    "kind": "decision",
                    "text": "采用分代上下文",
                    "rationale": "减少重复输入",
                    "source_message_id": eligible_source,
                }
            ],
        }
        return (
            {
                "tool_calls": [
                    {
                        "function": {
                            "name": "commit_context",
                            "arguments": json.dumps(
                                {"payload_json": json.dumps(output, ensure_ascii=False)},
                                ensure_ascii=False,
                            ),
                        },
                    }
                ]
            },
            {},
        )

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        compact,
    )
    result = await maintain_context(
        conversation_id,
        current_content="继续",
        references=[],
    )

    assert result.status == "compacted"
    assert result.after_ratio < result.before_ratio
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 2
        assert generation.trigger_tokens == 80_000
        assert generation.target_tokens == 30_000
        assert generation.target_ratio == 30
        assert generation.source_run_id
        assert generation.source_group_seq == 0
        assert json.loads(generation.raw_tail_message_ids_json) == message_ids[-12:]
        projection = json.loads(generation.history_projection_json)
        assert projection["version"] == 1
        assert len(projection["turns"]) == 6
        state = json.loads(generation.current_state_json)
        assert state["goal"]["source_message_ids"] == []
        assert session.scalar(
            select(func.count(Message.id)).where(Message.conversation_id == conversation_id)
        ) == len(message_ids)
        assert (
            session.scalar(
                select(func.count(ContextSegment.id)).where(
                    ContextSegment.conversation_id == conversation_id
                )
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count(ContextFact.id)).where(
                    ContextFact.conversation_id == conversation_id
                )
            )
            == 1
        )
        usage = session.scalar(
            select(ModelCallUsage).where(
                ModelCallUsage.conversation_id == conversation_id,
                ModelCallUsage.purpose == "compaction",
            )
        )
        assert usage is not None
        assert usage.generation_id == generation.id
        assert usage.run_id == f"context-compaction:{generation.id}"


@pytest.mark.asyncio
async def test_invalid_compaction_output_does_not_change_generation(monkeypatch, tmp_path: Path):
    conversation_id, _message_ids = _conversation_with_turns(tmp_path)
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: _pressure(0.90),
    )

    async def invalid(_self, _messages, _tools, **_kwargs):
        return {"content": "not-a-tool-call"}, {}

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        invalid,
    )
    with pytest.raises(ContextCompactionError, match="上下文压缩"):
        await maintain_context(
            conversation_id,
            current_content="继续",
            references=[],
        )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 1


@pytest.mark.asyncio
async def test_compaction_without_savings_rolls_back_pending_generation(
    monkeypatch, tmp_path: Path
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    pressures = iter((_pressure(0.90), _pressure(0.90)))
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: next(pressures),
    )

    async def compact(_self, _messages, _tools, **_kwargs):
        return _valid_compaction_decision(message_ids[0]), {}

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        compact,
    )
    with pytest.raises(ContextCompactionError, match="没有减少"):
        await maintain_context(
            conversation_id,
            current_content="继续",
            references=[],
        )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 1
        assert (
            session.scalar(
                select(func.count(ContextGeneration.id)).where(
                    ContextGeneration.conversation_id == conversation_id
                )
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count(ContextSegment.id)).where(
                    ContextSegment.conversation_id == conversation_id
                )
            )
            == 0
        )


@pytest.mark.asyncio
async def test_manual_compaction_without_savings_reports_not_needed(
    monkeypatch, tmp_path: Path
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    pressures = iter((_pressure(0.50), _pressure(0.50)))
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: next(pressures),
    )

    async def compact(_self, _messages, _tools, **_kwargs):
        return _valid_compaction_decision(message_ids[0]), {}

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        compact,
    )
    result = await maintain_context(
        conversation_id,
        current_content="",
        references=[],
        force=True,
    )

    assert result.status == "not_needed"
    assert result.before_ratio == result.after_ratio == 0.50
    assert result.generation == 1
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.current_generation_id is not None
        assert session.scalar(
            select(func.count(ContextGeneration.id)).where(
                ContextGeneration.conversation_id == conversation_id
            )
        ) == 1


@pytest.mark.asyncio
async def test_compaction_rejects_a_result_above_the_hard_target(
    monkeypatch, tmp_path: Path
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    pressures = iter((_pressure(0.90), _pressure(0.40)))
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: next(pressures),
    )

    async def compact(_self, _messages, _tools, **_kwargs):
        return _valid_compaction_decision(message_ids[0]), {}

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        compact,
    )
    with pytest.raises(ContextCompactionError, match="30000 token 目标"):
        await maintain_context(
            conversation_id,
            current_content="继续",
            references=[],
        )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 1


@pytest.mark.asyncio
async def test_manual_compaction_bypasses_high_water_when_history_exists(
    monkeypatch, tmp_path: Path
):
    conversation_id, message_ids = _conversation_with_turns(tmp_path)
    pressures = iter((_pressure(0.50), _pressure(0.30)))
    monkeypatch.setattr(
        "app.features.chat.context.compaction._request_context",
        lambda *_args, **_kwargs: next(pressures),
    )

    async def compact(_self, _messages, _tools, **_kwargs):
        return _valid_compaction_decision(message_ids[0]), {}

    monkeypatch.setattr(
        "app.features.chat.context.compaction.ModelClient.tool_decision_with_usage",
        compact,
    )
    result = await maintain_context(
        conversation_id,
        current_content="",
        references=[],
        force=True,
    )

    assert result.status == "compacted"
    assert result.before_ratio == 0.50
    assert result.after_ratio == 0.30
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        assert generation.generation == 2
        assert generation.reason == "manual"


def test_stable_prefix_hash_ignores_appended_dialogue_but_tracks_tools():
    base = [{"role": "system", "content": "rules"}]
    first = stable_prefix_hash(
        [*base, {"role": "user", "content": "first"}],
        [{"name": "read"}],
    )
    appended = stable_prefix_hash(
        [*base, {"role": "user", "content": "second"}],
        [{"name": "read"}],
    )
    changed_tools = stable_prefix_hash(base, [{"name": "write"}])
    dynamic_system = stable_prefix_hash(
        [*base, {"role": "system", "content": "dynamic handoff"}],
        [{"name": "read"}],
    )
    changed_base = stable_prefix_hash(
        [{"role": "system", "content": "changed rules"}],
        [{"name": "read"}],
    )

    assert first == appended
    assert first == dynamic_system
    assert first != changed_base
    assert first != changed_tools


def test_model_call_usage_persists_provider_cache_metrics_once(tmp_path: Path):
    conversation_id, _message_ids = _conversation_with_turns(tmp_path, count=1)
    with SessionLocal() as session:
        run = session.scalar(
            select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
        )
        state = ToolLoopState(
            [{"role": "user", "content": "current"}],
            call_usages=[
                {
                    "input_tokens": 1_000,
                    "cached_input_tokens": 750,
                    "output_tokens": 100,
                    "latency_ms": 120,
                    "purpose": "tool_decision",
                }
            ],
            prefix_hash="a" * 64,
        )
        store_call_usages(session, run, state)
        session.commit()

    with SessionLocal() as session:
        run = session.scalar(
            select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
        )
        store_call_usages(session, run, state)
        session.commit()
        usages = list(
            session.scalars(select(ModelCallUsage).where(ModelCallUsage.run_id == run.id))
        )
        assert len(usages) == 1
        assert usages[0].cached_input_tokens == 750
        assert usages[0].latency_ms == 120
        assert usages[0].purpose == "tool_decision"
        assert usages[0].cold_start_reason == "first_observed_call"
        assert usages[0].prefix_hash == "a" * 64


def test_model_call_usage_compares_cache_prefix_with_same_purpose(tmp_path: Path):
    conversation_id, _message_ids = _conversation_with_turns(tmp_path, count=1)
    with SessionLocal() as session:
        run = session.scalar(
            select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
        )
        session.add(
            ModelCallUsage(
                conversation_id=conversation_id,
                run_id="compaction-run",
                generation_id=run.generation_id,
                call_index=1,
                provider="test",
                model="test",
                purpose="compaction",
                prefix_hash="b" * 64,
            )
        )
        state = ToolLoopState(
            [{"role": "user", "content": "current"}],
            call_usages=[
                {
                    "purpose": "tool_decision",
                    "prefix_hash": "a" * 64,
                }
            ],
        )
        store_call_usages(session, run, state)
        session.commit()

        usage = session.scalar(
            select(ModelCallUsage).where(
                ModelCallUsage.run_id == run.id,
                ModelCallUsage.purpose == "tool_decision",
            )
        )
        assert usage.cold_start_reason == "first_observed_call"
