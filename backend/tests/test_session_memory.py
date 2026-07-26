import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context.history import run_history_turns
from app.features.chat.context.memory import (
    ContextTail,
    RunHandoff,
    RunHandoffDraft,
    TailGroup,
)
from app.features.chat.context.tail import tail_token_count
from app.features.chat.context.models import ModelCallUsage
from app.features.chat.api.schemas import RunCreate
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.runs.memory import synchronize_run_memory
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.runs.tool_session import prepare_chat_tool_session
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens
from app.runtime.tools.contracts import ToolRegistry
from app.runtime.tools.state import ToolLoopState
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def _group(
    seq: int,
    size: int = 500,
    *,
    kind: str = "evidence",
    tool_name: str = "read_file",
) -> TailGroup:
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": f"call-{seq}",
                "function": {"name": tool_name, "arguments": "{}"},
            }
        ],
    }
    results = [
        {
            "role": "tool",
            "tool_call_id": f"call-{seq}",
            "content": json.dumps({"summary": f"read-{seq}", "text": "x" * size}),
        }
    ]
    return TailGroup(
        seq=seq,
        assistant=assistant,
        results=results,
        kind=kind,
        tool_names=[tool_name],
        token_count=serialized_tokens([assistant, *results]),
    )


def _memory_decision(handoff: RunHandoff):
    return {
        "content": "",
        "tool_calls": [
            {
                "id": "memory",
                "function": {
                    "name": "commit_session_memory",
                    "arguments": handoff.model_dump_json(),
                },
            }
        ],
    }


def _run(tmp_path, groups: list[TailGroup]):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"memory-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="memory-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name=f"memory-project-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = activate_conversation(
            session,
            Conversation(project_id=project.id, chat_profile_id=profile.id),
        )
        user, assistant = message_pair(
            conversation,
            "实现框架",
            assistant_content="已完成本轮。",
            assistant_status="succeeded",
        )
        session.add_all([user, assistant])
        session.flush()
        tail = ContextTail(groups=groups)
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            status="running",
            context_tail_json=tail.model_dump_json(),
            context_tail_tokens=tail_token_count(tail),
        )
        session.add(run)
        session.commit()
        return run.id, conversation.id, project.id, profile.id, user.id, assistant.id


def _cleanup(ids):
    run_id, conversation_id, project_id, profile_id, _user_id, _assistant_id = ids
    with SessionLocal() as session:
        run_ids = list(
            session.scalars(
                select(ConversationRun.id).where(ConversationRun.conversation_id == conversation_id)
            )
        )
        session.execute(
            delete(ModelCallUsage).where(ModelCallUsage.conversation_id == conversation_id)
        )
        session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_(run_ids)))
        session.execute(
            delete(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
        )
        session.execute(delete(Message).where(Message.conversation_id == conversation_id))
        session.execute(delete(Conversation).where(Conversation.id == conversation_id))
        session.execute(delete(Project).where(Project.id == project_id))
        session.execute(delete(ModelProfile).where(ModelProfile.id == profile_id))
        session.commit()


@pytest.mark.asyncio
async def test_session_memory_commit_preserves_full_tail(tmp_path):
    groups = [_group(seq) for seq in range(1, 8)]
    ids = _run(tmp_path, groups)

    class Client:
        @staticmethod
        async def tool_decision_with_usage(messages, tools, **kwargs):
            assert len(messages) == 2
            assert set(json.loads(messages[1]["content"])) == {
                "previous_handoff",
                "unsummarized_tool_groups",
                "current_user_goal",
                "final_answer",
                "required_source_group_seq",
                "allowed_artifact_execution_ids",
            }
            assert tools[0]["function"]["name"] == "commit_session_memory"
            schema = tools[0]["function"]["parameters"]
            assert schema == RunHandoffDraft.model_json_schema()
            assert kwargs["tool_choice"] == "required"
            assert kwargs["max_tokens"] == 4_500
            return _memory_decision(
                RunHandoff(
                    current_objective="实现框架",
                    completed=["已读取核心文件"],
                    next_actions=["继续实现"],
                    source_group_seq=7,
                )
            ), {"input_tokens": 100, "output_tokens": 20}

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[group.model_dump(mode="json") for group in groups],
        group_seq=7,
    )
    retained_tokens = await synchronize_run_memory(
        ids[0],
        Client(),
        state,
        user_goal="实现框架",
        final_answer="已完成本轮。",
        force=True,
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        handoff = RunHandoff.model_validate_json(run.context_handoff_json)
        tail = ContextTail.model_validate_json(run.context_tail_json)
        assert handoff.source_group_seq == 7
        assert [group.seq for group in tail.groups] == list(range(1, 8))
        assert retained_tokens == run.context_tail_tokens == tail_token_count(tail)
        assert state.model_calls == 1
        assert state.call_usages[-1]["purpose"] == "session_memory"
        assert state.tool_calls_used == 0
    _cleanup(ids)


@pytest.mark.asyncio
async def test_forced_memory_sync_without_new_groups_does_not_call_model(tmp_path):
    ids = _run(tmp_path, [])

    class ForbiddenClient:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            raise AssertionError("没有新增工具组时不应调用 Session Memory")

    state = ToolLoopState([{"role": "user", "content": "读取另一个文档"}])

    assert (
        await synchronize_run_memory(
            ids[0],
            ForbiddenClient(),
            state,
            user_goal="读取另一个文档",
            final_answer="读取完成。",
            force=True,
        )
        is None
    )
    with SessionLocal() as session:
        assert session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == ids[0],
                RunEvent.event_type == "session_memory",
            )
        ) is None
    _cleanup(ids)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "groups",
    [
        [_group(1, 300_000)],
        [
            _group(1, kind="file_change", tool_name="edit_file"),
            _group(2, kind="execution", tool_name="shell"),
        ],
    ],
)
async def test_session_memory_triggers_after_token_or_verified_edit_milestone(
    tmp_path,
    groups,
):
    count = len(groups)
    ids = _run(tmp_path, groups)
    model_calls = 0

    class Client:
        @staticmethod
        async def tool_decision_with_usage(_messages, _tools, **_kwargs):
            nonlocal model_calls
            model_calls += 1
            return _memory_decision(
                RunHandoff(current_objective="实现框架", source_group_seq=count)
            ), {"input_tokens": 100, "output_tokens": 20}

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[group.model_dump(mode="json") for group in groups],
        group_seq=8,
    )
    tokens = await synchronize_run_memory(
        ids[0],
        Client(),
        state,
        user_goal="实现框架",
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        tail = ContextTail.model_validate_json(run.context_tail_json)
        assert tokens == tail_token_count(tail)
        assert len(tail.groups) == count
        assert run.context_handoff_group_seq == count
    assert (
        await synchronize_run_memory(
            ids[0],
            Client(),
            state,
            user_goal="实现框架",
        )
        is None
    )
    assert model_calls == 1
    _cleanup(ids)


def test_new_run_inherits_head_handoff_boundary(monkeypatch, tmp_path):
    groups = [_group(1)]
    ids = _run(tmp_path, groups)
    inherited = RunHandoff(
        current_objective="继续框架",
        decisions=["保持当前模块边界"],
        source_group_seq=1,
    )
    with SessionLocal() as session:
        previous = session.get(ConversationRun, ids[0])
        previous.status = "succeeded"
        previous.context_handoff_json = inherited.model_dump_json()
        previous.context_handoff_tokens = token_count(previous.context_handoff_json)
        previous.context_handoff_group_seq = 1
        conversation = session.get(Conversation, ids[1])
        conversation.active_head_run_id = previous.id
        session.commit()

        created = create_conversation_run(
            session,
            conversation,
            RunCreate(content="继续"),
        )
        session.commit()
        assert created.context_handoff_json == inherited.model_dump_json()
        assert created.context_handoff_group_seq == 1
        monkeypatch.setattr(
            "app.features.chat.runs.tool_session.prepare_chat_context",
            lambda *_args, **_kwargs: SimpleNamespace(
                messages=[{"role": "user", "content": "继续"}],
                registry=ToolRegistry([]),
                tool_policy="disabled",
                required_first_tool_names=frozenset(),
                limits=SimpleNamespace(
                    output_tokens=4_000,
                    input_tokens=60_000,
                ),
                tool_schema_tokens=0,
            ),
        )
        prepared = prepare_chat_tool_session(
            session,
            run=created,
            conversation=conversation,
            knowledge_scopes=(),
            profile=session.get(ModelProfile, created.model_profile_id),
            user_message=session.get(Message, created.user_message_id),
            workspace=Workspace.open(str(tmp_path)),
            knowledge_required=False,
            workspace_paths=(),
        )
        assert prepared.state.group_seq == 1
    _cleanup(ids)


@pytest.mark.asyncio
async def test_session_memory_failure_preserves_previous_handoff_and_raw_tail(tmp_path):
    groups = [_group(1)]
    ids = _run(tmp_path, groups)
    original_tail = ContextTail(groups=groups).model_dump_json()

    class InvalidClient:
        @staticmethod
        async def tool_decision_with_usage(_messages, _tools, **_kwargs):
            return {"content": "not a commit", "tool_calls": []}, {
                "input_tokens": 10,
                "output_tokens": 2,
            }

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[groups[0].model_dump(mode="json")],
        group_seq=1,
    )
    assert (
        await synchronize_run_memory(
            ids[0],
            InvalidClient(),
            state,
            user_goal="实现框架",
            force=True,
        )
        is None
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assert run.context_handoff_json == RunHandoff().model_dump_json()
        assert run.context_tail_json == original_tail
        assert state.model_calls == 1
        event = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == ids[0],
                RunEvent.event_type == "session_memory_rejected",
            )
        )
        assert event and event.status == "error"
    assert (
        await synchronize_run_memory(
            ids[0],
            InvalidClient(),
            state,
            user_goal="实现框架",
            force=True,
        )
        is None
    )
    with SessionLocal() as session:
        assert len(
            list(
                session.scalars(
                    select(RunEvent).where(
                        RunEvent.run_id == ids[0],
                        RunEvent.event_type == "session_memory_rejected",
                    )
                )
            )
        ) == 1
        assert state.model_calls == 1
    _cleanup(ids)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_handoff",
    [
        RunHandoff(current_objective="wrong boundary", source_group_seq=9),
        RunHandoff(
            current_objective="unknown artifact",
            artifact_execution_ids=["not-in-input"],
            source_group_seq=1,
        ),
    ],
)
async def test_session_memory_rejects_invalid_boundary_and_artifacts(
    tmp_path,
    invalid_handoff,
):
    groups = [_group(1)]
    ids = _run(tmp_path, groups)

    class InvalidClient:
        @staticmethod
        async def tool_decision_with_usage(_messages, _tools, **_kwargs):
            return _memory_decision(invalid_handoff), {
                "input_tokens": 10,
                "output_tokens": 2,
            }

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[groups[0].model_dump(mode="json")],
        group_seq=1,
    )
    assert (
        await synchronize_run_memory(
            ids[0],
            InvalidClient(),
            state,
            user_goal="实现框架",
            force=True,
        )
        is None
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assert run.context_handoff_json == RunHandoff().model_dump_json()
        assert len(ContextTail.model_validate_json(run.context_tail_json).groups) == 1
    _cleanup(ids)


@pytest.mark.asyncio
async def test_canceled_run_does_not_invoke_session_memory(tmp_path):
    groups = [_group(1)]
    ids = _run(tmp_path, groups)
    with SessionLocal() as session:
        session.get(ConversationRun, ids[0]).status = "canceled"
        session.commit()

    class ForbiddenClient:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            raise AssertionError("取消运行不应调用 Session Memory")

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[groups[0].model_dump(mode="json")],
        group_seq=1,
    )
    assert (
        await synchronize_run_memory(
            ids[0],
            ForbiddenClient(),
            state,
            user_goal="实现框架",
            force=True,
        )
        is None
    )
    _cleanup(ids)


@pytest.mark.asyncio
async def test_session_memory_cas_rejects_concurrent_handoff_change(tmp_path):
    groups = [_group(1)]
    ids = _run(tmp_path, groups)
    concurrent = RunHandoff(current_objective="concurrent update")

    class RacingClient:
        @staticmethod
        async def tool_decision_with_usage(_messages, _tools, **_kwargs):
            with SessionLocal() as session:
                run = session.get(ConversationRun, ids[0])
                run.context_handoff_json = concurrent.model_dump_json()
                run.context_handoff_tokens = token_count(run.context_handoff_json)
                session.commit()
            return _memory_decision(
                RunHandoff(current_objective="stale update", source_group_seq=1)
            ), {"input_tokens": 10, "output_tokens": 2}

    state = ToolLoopState(
        [{"role": "user", "content": "实现框架"}],
        groups=[groups[0].model_dump(mode="json")],
        group_seq=1,
    )
    assert (
        await synchronize_run_memory(
            ids[0],
            RacingClient(),
            state,
            user_goal="实现框架",
            force=True,
        )
        is None
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assert run.context_handoff_json == concurrent.model_dump_json()
        assert [
            group.seq for group in ContextTail.model_validate_json(run.context_tail_json).groups
        ] == [1]
    _cleanup(ids)


@pytest.mark.asyncio
async def test_history_keeps_full_tail_handoff_and_final_answer(tmp_path):
    groups = [_group(seq) for seq in range(1, 56)]
    ids = _run(tmp_path, groups)
    handoff = RunHandoff(current_objective="继续框架", source_group_seq=55)
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        run.status = "succeeded"
        run.context_handoff_json = handoff.model_dump_json()
        run.context_handoff_tokens = token_count(run.context_handoff_json)
        run.context_handoff_group_seq = 55
        session.commit()

        conversation = session.get(Conversation, ids[1])
        messages = list(
            session.scalars(
                select(Message).where(Message.conversation_id == ids[1]).order_by(Message.seq)
            )
        )
        turn = run_history_turns(session, conversation, messages)[0]
        assert [message["role"] for message in turn] == [
            "user",
            *(["assistant", "tool"] * 55),
            "system",
            "assistant",
        ]
        assert [turn[index]["tool_calls"][0]["id"] for index in range(1, 111, 2)] == [
            f"call-{seq}" for seq in range(1, 56)
        ]
        assert "继续框架" in turn[-2]["content"]
        assert turn[-1]["content"] == "已完成本轮。"
    _cleanup(ids)
