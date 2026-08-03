import json
from uuid import uuid4

from sqlalchemy import delete

from app.features.chat.workspace.ledger import build_execution_ledger
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.state import ToolLoopOutcome, ToolLoopState
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def test_execution_ledger_projects_results_without_raw_protocol_or_output(tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"ledger-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="ledger-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="ledger-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "修复并运行")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json='{"version":1,"workspace_paths":[],"knowledge_bases":[],"knowledge_explicit":false,"warnings":[]}',
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.flush()
        session.add_all(
            [
                ToolExecution(
                    run_id=run.id,
                    call_id="patch",
                    tool_name="edit_file",
                    arguments_json=tool_argument_audit_json(
                        {"path": "src/app.py", "operation": "replace"},
                        [{"label": "目标文件", "value": ["src/app.py"]}],
                    ),
                    status="completed",
                    result_json=json.dumps(
                        {
                            "summary": "已更新文件",
                            "data": {
                                "files": [
                                    {
                                        "path": "src/app.py",
                                        "operation": "replace",
                                        "diff": "RAW_SECRET_DIFF",
                                        "additions": 2,
                                        "deletions": 1,
                                        "sha256": "a" * 64,
                                    }
                                ]
                            },
                        }
                    ),
                ),
                ToolExecution(
                    run_id=run.id,
                    call_id="shell",
                    tool_name="shell",
                    arguments_json=tool_argument_audit_json(
                        {"command": "python app.py", "cwd": "."},
                        [
                            {"label": "命令", "value": "python app.py"},
                            {"label": "工作目录", "value": "."},
                        ],
                    ),
                    status="completed",
                    result_json=json.dumps(
                        {
                            "summary": "Shell 命令退出码 1",
                            "artifact_path": "artifacts/runs/secret/shell.log",
                            "data": {
                                "exit_code": 1,
                                "elapsed_ms": 31,
                                "stdout_tail": "RAW_STDOUT",
                                "stderr_tail": "RAW_STDERR",
                            },
                        }
                    ),
                ),
            ]
        )
        session.commit()
        outcome = ToolLoopOutcome(
            ToolLoopState([]),
            "",
            [],
            stop_reason="budget_exhausted",
            stop_detail="tool_budget_filtered",
        )
        ledger = build_execution_ledger(session, run.id, user.content, outcome)
        serialized = json.dumps(ledger, ensure_ascii=False)
        assert ledger["file_changes"][0]["path"] == "src/app.py"
        assert ledger["shell_executions"][0]["exit_code"] == 1
        assert ledger["shell_executions"][0]["artifact"] == "shell.log"
        assert "RAW_SECRET_DIFF" not in serialized
        assert "RAW_STDOUT" not in serialized
        assert "RAW_STDERR" not in serialized

        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == conversation.id))
        session.execute(delete(Conversation).where(Conversation.id == conversation.id))
        session.execute(delete(Project).where(Project.id == project.id))
        session.execute(delete(ModelProfile).where(ModelProfile.id == profile.id))
        session.commit()
