import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context.models import ContextFact, ContextGeneration, ModelCallUsage
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.context.working_set import (
    WORKING_SET_TOKEN_BUDGET,
    WorkingSetEvidence,
    collect_working_set_evidence,
    select_working_set,
)
from app.features.chat.runs.context_epoch import active_context_tokens
from app.features.chat.runs.context_epoch_runner import advance_context_epoch
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.runs.tool_session import loop_state_observer
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.ingestion.chunking import token_count
from app.runtime.context import stable_prefix_hash
from app.runtime.tools.prompt_lineage import record_prompt_request, tool_schema_hash
from app.runtime.tools.state import ToolLoopState


def _compaction_decision(source_message_id: str) -> dict:
    active_files = [f"file-{index}.txt" for index in range(12)]
    payload = {
        "current_state": {
            "version": 1,
            "goal": "继续完成长任务",
            "progress": {"completed": ["已处理旧工具结果"]},
            "verification": {},
            "active_files": active_files,
            "next_action": "继续下一批工具",
        },
        "rollup": {
            "summary": "旧工具结果已经处理，任务仍在继续。",
            "source_message_ids": [source_message_id],
            "completed": ["已处理旧工具结果"],
        },
        "facts": [
            {
                "kind": "finding",
                "text": "旧工具结果包含必须保留的事实",
                "source_message_id": source_message_id,
            }
        ],
    }
    return {
        "content": "",
        "tool_calls": [
            {
                "id": "compact-1",
                "function": {
                    "name": "commit_context",
                    "arguments": json.dumps(
                        {"payload_json": json.dumps(payload, ensure_ascii=False)}
                    ),
                },
            }
        ],
    }


def _tool_group(
    seq: int,
    call_id: str,
    content: str,
    *,
    internal_messages: list[dict] | None = None,
) -> dict:
    return {
        "seq": seq,
        "assistant": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        "results": [
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps({"summary": call_id, "text": content}),
            }
        ],
        "internal_messages": internal_messages or [],
        "context_keys": [f"file:{call_id}"],
        "kind": "evidence",
    }


def test_working_set_uses_priority_only_when_token_budget_overflows():
    under_budget = ["src/future.py", "src/recent.py"]
    assert select_working_set(
        under_budget,
        WorkingSetEvidence(
            changed_paths=("src/not-proposed.py",),
            recent_paths=("src/recent.py",),
        ),
    ) == under_budget

    model_paths = [
        f"src/{index:03d}-{'-'.join(f'{part:04x}' for part in range(80))}.py"
        for index in range(30)
    ]
    changed = "src/changed-but-not-verified.py"
    selected = select_working_set(
        [*model_paths, changed, "src/most-recent-read.py"],
        WorkingSetEvidence(
            changed_paths=(changed,),
            recent_paths=("src/most-recent-read.py",),
        ),
    )

    assert selected[0] == changed
    assert selected[1] == "src/most-recent-read.py"
    assert len(selected) < len(model_paths) + 2
    assert token_count(json.dumps(selected, ensure_ascii=False)) <= WORKING_SET_TOKEN_BUDGET


@pytest.mark.asyncio
async def test_active_l3_switches_generation_without_switching_run(monkeypatch, tmp_path):
    init_database()
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        project = Project(
            name=f"active-l3-{uuid4()}",
            root_path=str(tmp_path),
            root_key=str(tmp_path).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        parent = initialize_conversation_context(session, conversation)
        user = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=1,
            role="user",
            content="完成长任务",
        )
        assistant = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=2,
            role="assistant",
            content="",
            status="queued",
        )
        session.add_all([user, assistant])
        session.flush()
        parent.raw_tail_message_ids_json = json.dumps([user.id, assistant.id])
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=parent.id,
            initial_generation_id=parent.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(tmp_path),
            status="running",
        )
        session.add(run)
        session.flush()
        session.add_all(
            [
                ToolExecution(
                    run_id=run.id,
                    call_id="read-file-10",
                    tool_name="read_file",
                    arguments_json=tool_argument_audit_json(
                        {"path": "file-10.txt"},
                        [{"label": "文件", "value": "file-10.txt"}],
                    ),
                    result_json="{}",
                    status="completed",
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="edit-file-11",
                    tool_name="edit_file",
                    arguments_json=tool_argument_audit_json(
                        {"path": "file-11.txt"},
                        [{"label": "文件", "value": "file-11.txt"}],
                    ),
                    result_json="{}",
                    status="completed",
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="old-result",
                    tool_name="search_code",
                    arguments_json=tool_argument_audit_json(
                        {"query": "old-result"},
                        [{"label": "查询", "value": "old-result"}],
                    ),
                    result_json=json.dumps({"summary": "old-result"}),
                    status="completed",
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="recent-result",
                    tool_name="search_code",
                    arguments_json=tool_argument_audit_json(
                        {"query": "recent-result"},
                        [{"label": "查询", "value": "recent-result"}],
                    ),
                    result_json=json.dumps({"summary": "recent-result"}),
                    status="completed",
                ),
            ]
        )
        session.commit()
        ids = run.id, conversation.id, project.id, parent.id, user.id

    with SessionLocal() as session:
        evidence = collect_working_set_evidence(session, [ids[0]])
        assert evidence.changed_paths == ("file-11.txt",)
        assert set(evidence.recent_paths) == {"file-10.txt", "file-11.txt"}

    large_result = ",".join(f"item-{index}" for index in range(18_000))
    initial_messages = [
        {"role": "system", "content": "固定运行规则"},
        {"role": "user", "content": "完成长任务"},
    ]
    prefix_hash = stable_prefix_hash(initial_messages, [])
    state = ToolLoopState(
        initial_messages,
        groups=[
            _tool_group(
                1,
                "old-result",
                large_result,
                internal_messages=[
                    {"role": "user", "content": "活动 Skill 正文必须持续生效"}
                ],
            ),
            _tool_group(2, "recent-result", large_result),
        ],
        group_seq=2,
        input_limit=100_000,
        tool_schema_tokens=1_000,
        tool_schema_hash=tool_schema_hash([]),
        prefix_hash=prefix_hash,
        call_usages=[
            {
                "purpose": "tool_decision",
                "input_tokens": 20_000,
                "output_tokens": 100,
                "cached_input_tokens": 0,
                "prefix_hash": "parent-prefix",
            }
        ],
    )
    before = active_context_tokens(state)
    monkeypatch.setattr(
        "app.features.chat.runs.context_epoch.compaction_watermarks",
        lambda _limit: (1, 48_000),
    )

    class Client:
        calls = 0

        @staticmethod
        async def tool_decision_with_usage(messages, tools, **kwargs):
            Client.calls += 1
            assert tools[0]["function"]["name"] == "commit_context"
            assert kwargs["tool_choice"] == "required"
            assert "context_projection" in messages[-1]["content"]
            assert "recent-result" in messages[-1]["content"]
            assert "完成长任务" in messages[-1]["content"]
            return _compaction_decision(ids[4]), {
                "input_tokens": 20_000,
                "output_tokens": 500,
                "cached_input_tokens": 0,
            }

    checkpoint = '{"checkpoint":"saved"}'
    await loop_state_observer(ids[0], Client(), lambda _state: checkpoint)(state, 0)

    assert Client.calls == 1
    with SessionLocal() as session:
        assert session.get(ConversationRun, ids[0]).tool_checkpoint_json == checkpoint
    assert state.context_epoch == 1
    assert state.prefix_hash == prefix_hash
    assert state.group_seq == 2
    assert state.groups == []
    assert active_context_tokens(state) < before
    assert any("<current_state>" in message["content"] for message in state.initial_messages)
    assert any(
        "不得重复已完成的文件读取或工具动作" in message["content"]
        for message in state.initial_messages
    )
    assert any(
        message == {
            "role": "system",
            "content": "活动 Skill 正文必须持续生效",
        }
        for message in state.initial_messages
    )
    request_messages = [
        *state.initial_messages,
        *[
            message
            for group in state.groups
            for message in (group["assistant"], *group["results"])
        ],
    ]
    record_prompt_request(state, request_messages, [])
    assert state.lineage_epoch == 1

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        conversation = session.get(Conversation, ids[1])
        generation = session.get(ContextGeneration, run.generation_id)
        assert run.id == ids[0]
        assert run.initial_generation_id == ids[3]
        assert run.context_epoch == 1
        assert run.generation_id != ids[3]
        assert conversation.current_generation_id == run.generation_id
        assert generation.reason == "active_pressure"
        assert generation.parent_generation_id == ids[3]
        assert generation.source_run_id == run.id
        assert generation.source_group_seq == 2
        assert generation.before_tokens == before
        assert generation.after_tokens == run.context_used_tokens
        assert generation.trigger_tokens == 1
        assert generation.target_tokens == 48_000
        active_files = json.loads(generation.current_state_json)["active_files"]
        assert len(active_files) == 12
        assert active_files[0]["text"] == "file-0.txt"
        fact = session.scalar(
            select(ContextFact).where(ContextFact.created_generation_id == generation.id)
        )
        assert fact is not None
        assert fact.source_run_id == run.id
        assert json.loads(generation.raw_tail_message_ids_json) == [
            run.user_message_id,
            run.assistant_message_id,
        ]
        usages = list(
            session.scalars(
                select(ModelCallUsage)
                .where(
                    ModelCallUsage.run_id == run.id,
                )
                .order_by(ModelCallUsage.call_index)
            )
        )
        assert [item.purpose for item in usages] == ["tool_decision", "compaction"]
        assert usages[0].generation_id == ids[3]
        assert usages[1].generation_id == generation.id
        finished = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == run.id,
                RunEvent.event_type == "context_compaction_finished",
            )
        )
        assert finished is not None
        assert finished.title == "上下文压缩完成"
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == ids[1]))
        session.execute(delete(ContextGeneration).where(
            ContextGeneration.conversation_id == ids[1]
        ))
        session.execute(delete(Conversation).where(Conversation.id == ids[1]))
        session.execute(delete(Project).where(Project.id == ids[2]))
        session.commit()


@pytest.mark.asyncio
async def test_active_l3_failure_keeps_context_and_static_prefix(monkeypatch):
    initial = [
        {"role": "system", "content": "固定运行规则"},
        {"role": "user", "content": "继续任务"},
    ]
    state = ToolLoopState(
        initial_messages=[dict(message) for message in initial],
        input_limit=100_000,
        tool_schema_tokens=1_000,
        prefix_hash=stable_prefix_hash(initial, []),
    )
    before = state.to_dict()

    def fail_plan(_run_id, _state, **_kwargs):
        raise RuntimeError("compaction unavailable")

    monkeypatch.setattr(
        "app.features.chat.runs.context_epoch_runner.context_epoch._load_plan",
        fail_plan,
    )
    attempt = await advance_context_epoch("missing-run", object(), state)

    assert attempt.status == "failed"
    assert attempt.error == "compaction unavailable"
    assert state.initial_messages == before["initial_messages"]
    assert state.groups == before["groups"]
    assert state.context_epoch == before["context_epoch"]
    assert state.prefix_hash == before["prefix_hash"]
    assert state.context_compaction_failures == 1
