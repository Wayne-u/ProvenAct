import json
from uuid import uuid4

from sqlalchemy import delete

from app.features.chat.context.history import run_history_turns, select_recent_history
from app.features.chat.context.tail import ContextTail, TailGroup
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def _tool_turn(index: int, result: str) -> list[dict]:
    call_id = f"call-{index}"
    return [
        {"role": "user", "content": f"request {index}"},
        {
            "role": "assistant",
            "content": "working",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "read_file", "arguments": result},
                }
            ],
        },
        {"role": "tool", "tool_call_id": call_id, "content": result},
        {"role": "assistant", "content": f"answer {index}"},
    ]


def test_recent_history_expands_from_two_to_six_complete_turns():
    turns = [_tool_turn(index, '{"summary":"ok"}') for index in range(8)]

    selected, used = select_recent_history(turns)

    assert len(selected) == 6
    assert selected[0][0]["content"] == "request 2"
    assert selected[-1][-1]["content"] == "answer 7"
    assert used > 0


def test_oversized_recent_turns_stay_raw_until_l3():
    large = json.dumps({"summary": "large result", "content": "x " * 40_000})
    turns = [_tool_turn(index, large) for index in range(3)]

    selected, _used = select_recent_history(turns)

    assert len(selected) == 2
    assert all(turn[0]["role"] == "user" and turn[-1]["role"] == "assistant" for turn in selected)
    assert all(turn[2]["content"] == large for turn in selected)


def _context(tmp_path):
    workspace = Workspace.open(str(tmp_path))
    profile = ModelProfile(
        name=f"history-{uuid4()}",
        kind="chat",
        provider="deepseek",
        base_url="https://api.example.test",
        model="history-test",
        context_window=64_000,
        max_output_tokens=4_000,
    )
    project = Project(
        name=f"history-project-{uuid4()}",
        root_path=str(workspace.root),
        root_key=str(workspace.root).casefold(),
    )
    return workspace, profile, project


def _cleanup(session, conversation, project, profile, runs):
    session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_([run.id for run in runs])))
    for run in reversed(runs):
        session.delete(run)
    session.execute(delete(Message).where(Message.conversation_id == conversation.id))
    session.execute(delete(Conversation).where(Conversation.id == conversation.id))
    session.execute(delete(Project).where(Project.id == project.id))
    session.execute(delete(ModelProfile).where(ModelProfile.id == profile.id))
    session.commit()


def test_failed_run_history_keeps_goal_and_safe_summary_without_protocol(tmp_path):
    init_database()
    workspace, profile, project = _context(tmp_path)
    with SessionLocal() as session:
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(
            conversation,
            "修复登录错误",
            assistant_content="<tool_calls>泄漏</tool_calls>",
            assistant_status="failed",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="failed",
            stage="failed",
            error="<invoke>内部协议</invoke>",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.flush()
        session.add(
            ToolExecution(
                run_id=run.id,
                call_id="shell",
                tool_name="shell",
                status="error",
                error="退出码 1",
            )
        )
        session.commit()

        turns = run_history_turns(session, conversation, [user, assistant])
        summary = turns[0][1]["content"]
        assert turns[0][0]["content"] == "修复登录错误"
        assert "任务没有完成" in summary
        assert "shell（error）：退出码 1" in summary
        assert "tool_calls" not in summary
        assert "<invoke>" not in summary
        _cleanup(session, conversation, project, profile, [run])


def test_successful_history_includes_complete_raw_tool_groups(tmp_path):
    init_database()
    workspace, profile, project = _context(tmp_path)
    with SessionLocal() as session:
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(
            conversation,
            "读取模块",
            assistant_content="读取完成。",
        )
        session.add_all([user, assistant])
        session.flush()
        call = {
            "role": "assistant",
            "content": "正在读取",
            "tool_calls": [
                {
                    "id": "read",
                    "function": {"name": "read_file", "arguments": '{"path":"module.py"}'},
                }
            ],
        }
        result = {
            "role": "tool",
            "tool_call_id": "read",
            "content": '{"summary":"读取完成","text":"value = 2"}',
        }
        tail = ContextTail(
            groups=[
                TailGroup(
                    seq=1,
                    assistant=call,
                    results=[result],
                    kind="evidence",
                    tool_names=["read_file"],
                    token_count=serialized_tokens([call, result]),
                )
            ]
        )
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="succeeded",
            stage="done",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            context_tail_json=tail.model_dump_json(),
        )
        session.add(run)
        session.commit()

        turn = run_history_turns(session, conversation, [user, assistant])[0]
        assert [message["role"] for message in turn] == [
            "user",
            "assistant",
            "tool",
            "assistant",
        ]
        assert turn[2]["content"] == result["content"]
        assert turn[-1]["content"] == "读取完成。"
        _cleanup(session, conversation, project, profile, [run])
