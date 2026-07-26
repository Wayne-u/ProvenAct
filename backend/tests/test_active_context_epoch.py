import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context.models import ContextGeneration, ModelCallUsage
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.context_epoch import active_context_tokens
from app.features.chat.runs.models import ConversationRun, RunEvent
from app.features.chat.runs.tool_session import loop_state_observer
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.prompt_lineage import record_prompt_request, tool_schema_hash
from app.runtime.tools.state import ToolLoopState


def _compaction_decision(source_message_id: str) -> dict:
    payload = {
        "current_state": {
            "version": 1,
            "goal": "继续完成长任务",
            "progress": {"completed": ["已处理旧工具结果"]},
            "verification": {},
            "next_action": "继续下一批工具",
        },
        "rollup": {
            "summary": "旧工具结果已经处理，任务仍在继续。",
            "source_message_ids": [source_message_id],
            "completed": ["已处理旧工具结果"],
        },
        "facts": [],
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
        session.commit()
        ids = run.id, conversation.id, project.id, parent.id, user.id

    large_result = ",".join(f"item-{index}" for index in range(18_000))
    state = ToolLoopState(
        [
            {"role": "system", "content": "固定运行规则"},
            {"role": "user", "content": "完成长任务"},
        ],
        groups=[
            _tool_group(
                1,
                "old-result",
                large_result,
                internal_messages=[
                    {"role": "user", "content": "活动 Skill 正文必须持续生效"}
                ],
            ),
            _tool_group(2, "recent-result", "最近完整结果"),
        ],
        group_seq=2,
        input_limit=100_000,
        tool_schema_tokens=1_000,
        tool_schema_hash=tool_schema_hash([]),
    )
    before = active_context_tokens(state)
    monkeypatch.setattr(
        "app.features.chat.runs.context_epoch.compaction_watermarks",
        lambda _limit: (before - 1, 35_000),
    )

    class Client:
        calls = 0

        @staticmethod
        async def tool_decision_with_usage(messages, tools, **kwargs):
            Client.calls += 1
            assert tools[0]["function"]["name"] == "commit_context"
            assert kwargs["tool_choice"] == "required"
            assert "old-result" in messages[-1]["content"]
            assert "recent-result" not in messages[-1]["content"]
            return _compaction_decision(ids[4]), {
                "input_tokens": 20_000,
                "output_tokens": 500,
                "cached_input_tokens": 0,
            }

    await loop_state_observer(ids[0], Client())(state, 0)

    assert Client.calls == 1
    assert state.context_epoch == 1
    assert state.group_seq == 2
    assert [group["seq"] for group in state.groups] == [2]
    assert active_context_tokens(state) < before
    assert any("<current_state>" in message["content"] for message in state.initial_messages)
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
        assert generation.source_group_seq == 1
        assert generation.before_tokens == before
        assert generation.after_tokens == run.context_used_tokens
        assert generation.trigger_tokens == before - 1
        assert generation.target_tokens == 35_000
        assert json.loads(generation.raw_tail_message_ids_json) == [
            run.user_message_id,
            run.assistant_message_id,
        ]
        usage = session.scalar(
            select(ModelCallUsage).where(
                ModelCallUsage.run_id == run.id,
                ModelCallUsage.purpose == "compaction",
            )
        )
        assert usage is not None
        finished = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == run.id,
                RunEvent.event_type == "context_compaction_finished",
            )
        )
        assert finished is not None
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == ids[1]))
        session.execute(delete(ContextGeneration).where(
            ContextGeneration.conversation_id == ids[1]
        ))
        session.execute(delete(Conversation).where(Conversation.id == ids[1]))
        session.execute(delete(Project).where(Project.id == ids[2]))
        session.commit()
