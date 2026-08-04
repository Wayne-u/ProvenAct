import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.supervisor import ConversationRunSupervisor
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.inference import local_inference_slot
from tests.context_test_utils import activate_conversation, message_pair


def _queued_runs(root: Path, count: int) -> list[str]:
    init_database()
    token = uuid4().hex
    with SessionLocal.begin() as session:
        session.execute(
            update(ConversationRun)
            .where(ConversationRun.status == "queued")
            .values(status="canceled")
        )
        profile = ModelProfile(
            name=f"supervisor-profile-{token}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
        )
        project = Project(
            name=f"supervisor-project-{token}",
            root_path=str(root),
            root_key=str(root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        run_ids = []
        for index in range(count):
            conversation = Conversation(
                project_id=project.id,
                chat_profile_id=profile.id,
            )
            activate_conversation(session, conversation)
            user, assistant = message_pair(
                conversation,
                f"run {index}",
                assistant_status="queued",
                start_seq=1,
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
                workspace_root=str(root),
            )
            session.add(run)
            session.flush()
            run_ids.append(run.id)
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(ConversationRun.id)
                .where(ConversationRun.id.in_(run_ids))
                .order_by(
                    ConversationRun.updated_at,
                    ConversationRun.created_at,
                    ConversationRun.id,
                )
            )
        )


async def _wait_until(predicate, *, timeout: float = 2) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_run_supervisor_fills_four_slots_then_starts_the_fifth(tmp_path: Path):
    run_ids = _queued_runs(tmp_path, 5)
    releases = {run_id: asyncio.Event() for run_id in run_ids}
    started: set[str] = set()
    four_started = asyncio.Event()
    active = 0
    peak = 0

    async def process(run_id: str) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        started.add(run_id)
        if len(started) == 4:
            four_started.set()
        try:
            await releases[run_id].wait()
        finally:
            active -= 1
        with SessionLocal.begin() as session:
            run = session.get(ConversationRun, run_id)
            run.status = "succeeded"

    supervisor = ConversationRunSupervisor(process, parallelism=4)
    await supervisor.start()
    assert await supervisor.fill() == 4
    await asyncio.wait_for(four_started.wait(), timeout=2)

    waiting = next(iter(set(run_ids) - started))
    with SessionLocal() as session:
        assert session.get(ConversationRun, waiting).status == "queued"
    assert supervisor.active_count == 4
    assert peak == 4

    releases[next(iter(started))].set()
    await _wait_until(lambda: supervisor.active_count == 3)
    assert await supervisor.fill() == 1
    await _wait_until(lambda: len(started) == 5)
    assert waiting in started
    assert peak == 4

    for release in releases.values():
        release.set()
    await supervisor.wait_for_idle()
    assert supervisor.active_run_ids == ()


@pytest.mark.asyncio
async def test_run_supervisor_cancel_is_exact_and_stop_requests_all(
    tmp_path: Path,
):
    run_ids = _queued_runs(tmp_path, 3)
    started: set[str] = set()
    canceled: set[str] = set()
    all_started = asyncio.Event()

    async def process(run_id: str) -> None:
        started.add(run_id)
        if len(started) == 3:
            all_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            canceled.add(run_id)
            raise

    supervisor = ConversationRunSupervisor(process, parallelism=4)
    await supervisor.start()
    assert await supervisor.fill() == 3
    await asyncio.wait_for(all_started.wait(), timeout=2)

    first = run_ids[0]
    assert supervisor.cancel(first) is True
    await _wait_until(lambda: first not in supervisor.active_run_ids)
    assert canceled == {first}
    assert set(supervisor.active_run_ids) == set(run_ids[1:])

    await supervisor.stop()
    assert canceled == set(run_ids)
    assert supervisor.active_run_ids == ()
    with SessionLocal() as session:
        statuses = {
            session.get(ConversationRun, run_id).status for run_id in run_ids[1:]
        }
    assert statuses == {"canceling"}


@pytest.mark.asyncio
async def test_run_supervisor_marks_guidance_interrupt(tmp_path: Path):
    run_id = _queued_runs(tmp_path, 1)[0]
    started = asyncio.Event()
    reason = []

    async def process(_run_id: str) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            reason.extend(exc.args)
            raise

    supervisor = ConversationRunSupervisor(process, parallelism=1)
    await supervisor.start()
    assert supervisor.launch(run_id)
    await started.wait()
    assert supervisor.interrupt_for_guidance(run_id)
    await supervisor.wait_for_idle()
    assert reason == ["guidance"]


@pytest.mark.asyncio
async def test_approval_and_failure_release_slots_without_blocking_other_runs(
    tmp_path: Path,
):
    run_ids = _queued_runs(tmp_path, 3)
    third_started = asyncio.Event()
    release_third = asyncio.Event()

    async def set_status(run_id: str, status: str) -> None:
        with SessionLocal.begin() as session:
            session.get(ConversationRun, run_id).status = status

    async def process(run_id: str) -> None:
        if run_id == run_ids[0]:
            await set_status(run_id, "awaiting_approval")
            return
        if run_id == run_ids[1]:
            await set_status(run_id, "failed")
            raise RuntimeError("isolated failure")
        third_started.set()
        await release_third.wait()
        await set_status(run_id, "succeeded")

    supervisor = ConversationRunSupervisor(process, parallelism=2)
    await supervisor.start()
    assert await supervisor.fill() == 2
    await _wait_until(lambda: supervisor.active_count == 0)

    assert await supervisor.fill() == 1
    await asyncio.wait_for(third_started.wait(), timeout=2)
    assert supervisor.active_run_ids == (run_ids[2],)

    release_third.set()
    await supervisor.wait_for_idle()
    with SessionLocal() as session:
        statuses = [
            session.get(ConversationRun, run_id).status for run_id in run_ids
        ]
    assert statuses == ["awaiting_approval", "failed", "succeeded"]


@pytest.mark.asyncio
async def test_local_inference_gate_uses_configured_shared_capacity(monkeypatch):
    import app.runtime.inference as inference

    inference._GATES.clear()
    monkeypatch.setattr(
        inference,
        "get_settings",
        lambda: SimpleNamespace(local_inference_parallelism=1),
    )
    active = 0
    peak = 0

    async def infer() -> None:
        nonlocal active, peak
        async with local_inference_slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1

    await asyncio.gather(*(infer() for _ in range(4)))

    assert peak == 1
