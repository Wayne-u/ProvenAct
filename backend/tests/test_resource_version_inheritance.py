import json
from uuid import uuid4

import pytest

from app.features.chat.context.working_set import inherited_resource_versions
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.projects.models import Project
from app.features.tools.workspace_tools import chat_workspace_tools
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace, read_text_file
from tests.context_test_utils import activate_conversation, message_pair


@pytest.mark.asyncio
async def test_followup_inherits_verified_workspace_file_versions(tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    source = tmp_path / "src" / "app.py"
    source.parent.mkdir()
    source.write_text("value = 1\n", encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("known\n", encoding="utf-8")
    source_hash = read_text_file(source)[1]
    readme_hash = read_text_file(readme)[1]

    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"resource-lineage-{uuid4()}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.invalid/v1",
            model="test",
            context_window=10_000,
            max_output_tokens=1_000,
        )
        project = Project(
            name=f"resource-lineage-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = activate_conversation(
            session,
            Conversation(project_id=project.id, chat_profile_id=profile.id),
        )
        first_user, first_assistant = message_pair(
            conversation,
            "first",
            start_seq=1,
        )
        next_user, next_assistant = message_pair(
            conversation,
            "follow-up",
            start_seq=3,
        )
        session.add_all([first_user, first_assistant, next_user, next_assistant])
        session.flush()
        first_run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=first_user.id,
            assistant_message_id=first_assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(workspace.root),
            status="succeeded",
        )
        next_run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=next_user.id,
            assistant_message_id=next_assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(workspace.root),
            status="running",
        )
        session.add_all([first_run, next_run])
        session.flush()
        session.add_all(
            [
                ToolExecution(
                    run_id=first_run.id,
                    call_id="read-readme",
                    tool_name="read_file",
                    status="completed",
                    arguments_json=tool_argument_audit_json(
                        {"path": "README.md"},
                        [{"label": "路径", "value": "README.md"}],
                    ),
                    result_json=json.dumps(
                        {"data": {"path": "README.md", "content_hash": readme_hash}}
                    ),
                ),
                ToolExecution(
                    run_id=first_run.id,
                    call_id="edit-source",
                    tool_name="edit_file",
                    status="completed",
                    arguments_json=tool_argument_audit_json(
                        {"path": "src/app.py"},
                        [{"label": "路径", "value": "src/app.py"}],
                    ),
                    result_json=json.dumps(
                        {
                            "data": {
                                "files": [
                                    {"path": "src/app.py", "sha256": source_hash}
                                ]
                            }
                        }
                    ),
                ),
            ]
        )
        session.commit()
        versions = inherited_resource_versions(session, next_run, workspace)

    assert set(versions.values()) == {readme_hash, source_hash}
    runtime = ToolRuntime(ToolRegistry(chat_workspace_tools(workspace)))
    await runtime.invoke(
        ToolContext(next_run.id, resource_versions=versions),
        runtime.prepare(
            "edit_file",
            {
                "path": "src/app.py",
                "old_text": "value = 1",
                "new_text": "value = 2",
            },
        ),
        artifact_call_id="followup-edit",
    )
    assert source.read_text(encoding="utf-8") == "value = 2\n"

    readme.write_text("changed outside the run\n", encoding="utf-8")
    with pytest.raises(ToolFailure) as stale:
        await runtime.invoke(
            ToolContext(next_run.id, resource_versions=versions),
            runtime.prepare(
                "edit_file",
                {
                    "path": "README.md",
                    "old_text": "known",
                    "new_text": "updated",
                },
            ),
            artifact_call_id="stale-followup-edit",
        )
    assert stale.value.code == "RESOURCE_CHANGED"
    assert readme.read_text(encoding="utf-8") == "changed outside the run\n"
