from uuid import uuid4

from sqlalchemy import delete

from app.features.chat.models import ConversationRun, ToolExecution
from app.features.chat.run_history import run_history_turns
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
