import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.api.runs import cancel_run
from app.features.chat.runs.cleanup import delete_conversation_runs
from app.features.chat.runs.events import tool_observer
from app.features.chat.scope import RunScopeSnapshot
from tests.context_test_utils import activate_conversation, message_pair
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.contracts import (
    InvokedTool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.execution_profile import serial_profile
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolActivity, ToolLoopState
from app.runtime.workspace.paths import Workspace


@pytest.mark.asyncio
async def test_completed_tool_observation_survives_run_cancellation():
    class EmptyInput(BaseModel):
        pass

    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return {
                "content": "",
                "tool_calls": [{
                    "id": "mutation-1",
                    "function": {"name": "mutate", "arguments": "{}"},
                }],
            }, {}

    side_effects: list[str] = []
    observation_started = asyncio.Event()
    release_observation = asyncio.Event()
    observation_finished = asyncio.Event()

    async def mutate(_context, _value):
        side_effects.append("completed")
        return ToolResult({"changed": True}, "修改完成")

    async def observe(activity):
        if activity.phase != "finished":
            return
        observation_started.set()
        await release_observation.wait()
        observation_finished.set()

    runtime = ToolRuntime(
        ToolRegistry([
            ToolSpec(
                "mutate",
                "修改",
                "",
                EmptyInput,
                mutate,
                lambda _value: [],
                execution=serial_profile(effect="mutating"),
            )
        ])
    )
    task = asyncio.create_task(
        run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "修改"}]),
            runtime,
            ToolContext("run"),
            max_rounds=1,
            max_tool_calls=1,
            max_output_tokens=100,
            max_tool_result_tokens=100,
            max_context_tokens=10_000,
            thinking_effort="off",
            observer=observe,
        )
    )
    await asyncio.wait_for(observation_started.wait(), 1)
    task.cancel()
    release_observation.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(observation_finished.wait(), 1)

    assert side_effects == ["completed"]


@pytest.mark.asyncio
async def test_finished_side_effect_and_cancel_are_serialized(
    tmp_path: Path,
    monkeypatch,
):
    init_database()
    workspace = Workspace.open(str(tmp_path))

    class EmptyInput(BaseModel):
        pass

    async def mutate(_context, _value):
        return ToolResult({"changed": True}, "修改完成")

    registry = ToolRegistry([
        ToolSpec(
            "mutate",
            "修改",
            "",
            EmptyInput,
            mutate,
            lambda _value: [],
            execution=serial_profile(effect="mutating"),
        )
    ])
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"finished-cancel-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="finished-cancel",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="finished-cancel",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "修改", assistant_status="running")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="running",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.commit()
        ids = {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
            "run": run.id,
        }

    observe = tool_observer(ids["run"], registry)
    await observe(ToolActivity("planned", "call-1", "mutate", {}))
    await observe(ToolActivity("started", "call-1", "mutate", {}))
    await observe(
        ToolActivity(
            "progress",
            "call-1",
            "mutate",
            {},
            progress_channel="stdout",
            progress_text="partial output",
        )
    )
    finished_has_lock = Event()
    release_finished = Event()
    cancel_claiming = Event()
    from app.features.chat.api import runs as chat_router
    from app.features.chat.runs import events as run_events

    original_fields = run_events._field_dicts
    original_claim = chat_router.claim_run_project_write

    def blocked_fields(fields):
        finished_has_lock.set()
        assert release_finished.wait(2)
        return original_fields(fields)

    def tracked_claim(session, run_id):
        cancel_claiming.set()
        return original_claim(session, run_id)

    monkeypatch.setattr(run_events, "_field_dicts", blocked_fields)
    monkeypatch.setattr(chat_router, "claim_run_project_write", tracked_claim)
    finished_activity = ToolActivity(
        "finished",
        "call-1",
        "mutate",
        {},
        invoked=InvokedTool(
            "mutate",
            "修改",
            [],
            ToolResult({"changed": True}, "修改完成"),
        ),
    )

    def finish() -> None:
        asyncio.run(observe(finished_activity))

    def cancel() -> str:
        with SessionLocal() as session:
            return asyncio.run(cancel_run(ids["run"], session)).status

    with ThreadPoolExecutor(max_workers=2) as executor:
        finished_future = executor.submit(finish)
        assert finished_has_lock.wait(2)
        cancel_future = executor.submit(cancel)
        assert cancel_claiming.wait(2)
        time.sleep(0.05)
        release_finished.set()
        finished_future.result(timeout=2)
        assert cancel_future.result(timeout=2) == "canceled"

    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, ids["run"])
            execution = session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == ids["run"])
            )
            progress = session.scalar(
                select(RunEvent).where(
                    RunEvent.run_id == ids["run"],
                    RunEvent.event_type == "tool_progress",
                )
            )
            assert run.status == "canceled"
            assert run.current_activity == "已取消"
            assert execution.status == "completed"
            assert json.loads(execution.result_json)["data"] == {"changed": True}
            assert progress.detail == "partial output"
            assert json.loads(progress.fields_json) == [
                {"label": "输出通道", "value": "stdout"}
            ]
    finally:
        with SessionLocal() as session:
            delete_conversation_runs(session, [ids["conversation"]])
            session.execute(
                delete(Message).where(Message.conversation_id == ids["conversation"])
            )
            session.execute(
                delete(Conversation).where(Conversation.id == ids["conversation"])
            )
            session.execute(delete(Project).where(Project.id == ids["project"]))
            session.execute(
                delete(ModelProfile).where(ModelProfile.id == ids["profile"])
            )
            session.commit()
