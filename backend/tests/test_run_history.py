import hashlib
import json
from uuid import uuid4

from sqlalchemy import delete

from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.context.history import run_history_turns
from app.features.chat.context.memory import RunHandoff
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def test_failed_run_history_keeps_goal_and_safe_summary_without_protocol(tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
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
            name="history-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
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
        assert turns[0][0]["content"] == "修复登录错误"
        summary = turns[0][1]["content"]
        assert "任务没有完成" in summary
        assert "shell（error）：退出码 1" in summary
        assert "tool_calls" not in summary
        assert "<invoke>" not in summary

        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == conversation.id))
        session.execute(delete(Conversation).where(Conversation.id == conversation.id))
        session.execute(delete(Project).where(Project.id == project.id))
        session.execute(delete(ModelProfile).where(ModelProfile.id == profile.id))
        session.commit()


def test_successful_history_uses_latest_structured_handoff(tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    target = tmp_path / "module.py"
    target.write_text("value = 2\n", encoding="utf-8")
    current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"receipt-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="receipt-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="receipt-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(
            conversation,
            "修复模块",
            assistant_content="已修复并通过测试。",
        )
        session.add_all([user, assistant])
        session.flush()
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
        )
        session.add(run)
        session.flush()
        session.add_all(
            [
                ToolExecution(
                    run_id=run.id,
                    call_id="read",
                    tool_name="read_file",
                    status="completed",
                    result_json=json.dumps(
                        {
                            "data": {
                                "path": "module.py",
                                "content_hash": "0" * 64,
                                "content": "value = 1\n",
                                "start_line": 1,
                                "end_line": 1,
                            }
                        }
                    ),
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="edit",
                    tool_name="edit_file",
                    status="completed",
                    result_json=json.dumps(
                        {
                            "data": {
                                "files": [
                                    {
                                        "path": "module.py",
                                        "sha256": current_hash,
                                        "operation": "replace",
                                        "diff": "-value = 1\n+value = 2",
                                    }
                                ]
                            }
                        }
                    ),
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="test",
                    tool_name="shell",
                    status="completed",
                    result_json=json.dumps(
                        {
                            "data": {
                                "command": "pytest -q",
                                "exit_code": 0,
                                "stdout_tail": "1 passed",
                                "stderr_tail": "",
                            }
                        }
                    ),
                ),
            ]
        )
        next_user, next_assistant = message_pair(
            conversation,
            "继续检查",
            assistant_content="复查通过。",
            start_seq=3,
        )
        session.add_all([next_user, next_assistant])
        session.flush()
        next_run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=next_user.id,
            assistant_message_id=next_assistant.id,
            status="succeeded",
            stage="done",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            context_handoff_json=RunHandoff(
                current_objective="复查已修复模块",
                changed_files=[f"module.py sha256={current_hash}"],
                verification=["pytest -q: 2 passed"],
            ).model_dump_json(),
        )
        session.add(next_run)
        session.flush()
        session.add_all(
            [
                ToolExecution(
                    run_id=next_run.id,
                    call_id="read-latest",
                    tool_name="read_file",
                    status="completed",
                    result_json=json.dumps(
                        {
                            "data": {
                                "path": "module.py",
                                "content_hash": current_hash,
                                "content": "value = 2\n",
                                "start_line": 1,
                                "end_line": 1,
                            }
                        }
                    ),
                ),
                ToolExecution(
                    run_id=next_run.id,
                    call_id="test-latest",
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
                ),
            ]
        )
        session.commit()

        turns = run_history_turns(
            session,
            conversation,
            [user, assistant, next_user, next_assistant],
        )
        assert len(turns[0]) == 2
        assert len(turns[1]) == 3
        latest = turns[1][1]["content"]
        assert turns[1][1]["role"] == "system"
        assert "结构化 Session Memory" in latest
        assert "sha256=" + current_hash in latest
        assert "2 passed" in latest
        assert "1 passed" not in latest
        assert turns[1][-1]["content"] == "复查通过。"
        session.execute(
            delete(ToolExecution).where(ToolExecution.run_id.in_([run.id, next_run.id]))
        )
        session.delete(next_run)
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == conversation.id))
        session.execute(delete(Conversation).where(Conversation.id == conversation.id))
        session.execute(delete(Project).where(Project.id == project.id))
        session.execute(delete(ModelProfile).where(ModelProfile.id == profile.id))
        session.commit()
