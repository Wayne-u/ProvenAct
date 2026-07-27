import asyncio
import shutil
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.features.chat.runs.models import (
    ConversationRun,
    RuntimeTask,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.tasks.registry import TaskCompletion, TaskRegistry, task_registry
from app.features.projects.models import Project
from app.features.tools.shell_tasks import start_shell_task
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.execution.powershell_analyzer import PowerShellAnalyzer
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.errors import ToolFailure
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def _conversation_runs(count: int = 1) -> list[str]:
    init_database()
    token = uuid4().hex
    with SessionLocal.begin() as session:
        profile = ModelProfile(
            name=f"runtime-task-profile-{token}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="runtime-task-model",
        )
        project = Project(
            name=f"runtime-task-project-{token}",
            root_path=f"C:/runtime-task-project-{token}",
            root_key=f"c:/runtime-task-project-{token}",
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, conversation)
        run_ids = []
        for index in range(count):
            user, assistant = message_pair(
                conversation,
                f"task {index}",
                assistant_content="done",
                start_seq=index * 2 + 1,
            )
            session.add_all([user, assistant])
            session.flush()
            run = ConversationRun(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=conversation.current_generation_id,
                user_message_id=user.id,
                assistant_message_id=assistant.id,
                model_profile_id=profile.id,
                scope_json="{}",
                workspace_root=project.root_path,
                status="succeeded",
            )
            session.add(run)
            session.flush()
            run_ids.append(run.id)
        return run_ids


@pytest.mark.asyncio
async def test_runtime_task_persists_completion_and_allows_same_conversation():
    owner_run, later_run = _conversation_runs(2)
    registry = TaskRegistry()
    release = asyncio.Event()

    async def work():
        await release.wait()
        return TaskCompletion("succeeded", {"exit_code": 0, "stdout_tail": "done"})

    task_id = registry.submit(owner_run, "background-call", "shell", work)
    running = await registry.read(later_run, task_id)
    assert running["status"] in {"queued", "running"}

    release.set()
    completed = await registry.read(later_run, task_id, wait_seconds=1)
    assert completed["status"] == "succeeded"
    assert completed["result"]["stdout_tail"] == "done"


@pytest.mark.asyncio
async def test_runtime_task_cancel_and_restart_are_terminal():
    run_id = _conversation_runs()[0]
    registry = TaskRegistry()
    blocked = asyncio.Event()

    async def work():
        await blocked.wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(run_id, "cancel-call", "shell", work)
    canceled = await registry.cancel(run_id, task_id)
    assert canceled["status"] == "canceled"

    with SessionLocal.begin() as session:
        interrupted = RuntimeTask(
            run_id=run_id,
            call_id="restart-call",
            kind="shell",
            status="running",
        )
        session.add(interrupted)
        session.flush()
        interrupted_id = interrupted.id

    await registry.start()
    with SessionLocal() as session:
        recovered = session.scalar(
            select(RuntimeTask).where(RuntimeTask.id == interrupted_id)
        )
        assert recovered.status == "interrupted"
        assert "服务重启" in recovered.error


@pytest.mark.asyncio
async def test_runtime_task_is_hidden_from_other_conversations():
    owner_run = _conversation_runs()[0]
    other_run = _conversation_runs()[0]
    registry = TaskRegistry()

    async def work():
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(owner_run, "private-call", "shell", work)

    with pytest.raises(ToolFailure) as error:
        await registry.read(other_run, task_id, wait_seconds=1)

    assert error.value.code == "TASK_NOT_FOUND"
    await registry.read(owner_run, task_id, wait_seconds=1)


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is required")
@pytest.mark.asyncio
async def test_background_shell_runs_after_creation_audit_is_completed(tmp_path):
    run_id = _conversation_runs()[0]
    call_id = "background-shell-call"
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Content result.txt 'done'; Write-Output 'background done'",
    )
    with SessionLocal.begin() as session:
        execution = ToolExecution(
            run_id=run_id,
            call_id=call_id,
            tool_name="shell",
            effect="mutating",
            side_effect_started=True,
            status="completed",
        )
        session.add(execution)
        session.flush()
        execution_id = execution.id

    try:
        task_id = start_shell_task(
            workspace,
            ToolContext(run_id, call_id=call_id),
            plan,
            30,
        )
        completed = await task_registry.read(run_id, task_id, wait_seconds=10)

        assert completed["status"] == "succeeded"
        assert completed["result"]["shell_version"] == plan.shell_version
        assert "background done" in completed["result"]["stdout_tail"]
        assert (tmp_path / "result.txt").read_text(encoding="utf-8").strip() == "done"
        with SessionLocal() as session:
            patches = session.scalars(
                select(WorkspacePatch).where(
                    WorkspacePatch.tool_execution_id == execution_id
                )
            ).all()
        assert [patch.path for patch in patches] == ["result.txt"]
    finally:
        delete_run_artifacts([run_id])
