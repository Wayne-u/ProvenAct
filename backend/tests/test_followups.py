from __future__ import annotations

import json
import hashlib
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.features.chat.context.models import ContextGeneration
from app.features.chat.attachments import StagedAttachment
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.context.history import run_history_turn
from app.features.chat.followups.guidance import run_boundary_inputs
from app.features.chat.followups.guidance import recover_orphaned_guidance
from app.features.chat.followups.api import list_followups, steer_run
from app.features.chat.followups.models import ConversationFollowUp
from app.features.chat.followups.promotion import (
    _pending_candidates,
    _promote_conversation,
    _run_body,
)
from app.features.chat.followups.schemas import (
    ComposerMention,
    FollowUpWrite,
    RetainedAttachment,
    SteerCreate,
)
from app.features.chat.followups.service import (
    FollowUpConflict,
    begin_edit,
    cancel_edit,
    create_followup,
    followup_read,
    save_edit,
    followup_attachments,
)
from app.features.chat.api.conversations import list_messages
from app.features.chat.runs.events import add_event, narrative_observer
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolApproval
from app.features.chat.runs.tool_session import _Checkpoint
from app.features.chat.scope import ScopeError
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.state import ToolLoopState
from app.runtime.tools.context import ToolContextBuffer


def _active_conversation(tmp_path) -> tuple[str, str, str]:
    init_database()
    with SessionLocal() as session:
        profile = session.query(ModelProfile).filter_by(kind="chat", is_enabled=True).first()
        assert profile
        root = tmp_path / str(uuid4())
        root.mkdir()
        project = Project(
            name=f"followups-{uuid4()}",
            root_path=str(root),
            root_key=str(root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        initialize_conversation_context(session, conversation)
        user = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=1,
            role="user",
            content="start",
        )
        assistant = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=2,
            role="assistant",
            content="",
            status="running",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            initial_generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="running",
            stage="chatting",
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(root),
        )
        session.add(run)
        session.flush()
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        generation.raw_tail_message_ids_json = json.dumps([user.id, assistant.id])
        conversation.active_head_run_id = run.id
        conversation.next_message_seq = 3
        session.commit()
        return conversation.id, run.id, profile.id


def _body(profile_id: str, content: str, *, effort: str = "low") -> FollowUpWrite:
    return FollowUpWrite(
        content=content,
        composer_text=content,
        chat_profile_id=profile_id,
        thinking_effort=effort,
        permission_mode="full_access",
    )


def _staged(tmp_path, ordinal: int, value: bytes) -> StagedAttachment:
    path = tmp_path / f"staged-{uuid4()}"
    path.write_bytes(value)
    digest = hashlib.sha256(value).hexdigest()
    return StagedAttachment(
        ordinal=ordinal,
        display_name=f"file-{ordinal}.txt",
        mime_type="text/plain",
        size_bytes=len(value),
        sha256=digest,
        path=path,
        is_image=False,
    )


def test_followup_slot_keeps_config_snapshot_and_rejects_a_second_message(tmp_path):
    conversation_id, _run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        body = _body(profile_id, "first").model_copy(
            update={
                "agent_mode": "plan",
                "requested_skill": "review-code",
                "skill_arguments": "first",
            }
        )
        item = create_followup(session, conversation_id, body, [])
        session.commit()
        assert item.thinking_effort == "low"
        assert item.permission_mode == "full_access"
        assert item.agent_mode == "plan"
        assert item.requested_skill == "review-code"
        assert _run_body(item).requested_skill == "review-code"
        assert followup_read(session, item).skill_arguments == "first"
        with pytest.raises(FollowUpConflict) as raised:
            create_followup(session, conversation_id, _body(profile_id, "second"), [])
        assert raised.value.code == "FOLLOWUP_SLOT_OCCUPIED"


def test_followup_skill_fields_match_run_creation_constraints():
    with pytest.raises(ValueError):
        FollowUpWrite.model_validate({"content": "run", "requested_skill": "Invalid Skill"})
    with pytest.raises(ValueError):
        FollowUpWrite.model_validate({"content": "run", "skill_arguments": "x" * 10_001})


def test_editing_pauses_promotion_and_preserves_slot_position(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        first = create_followup(session, conversation_id, _body(profile_id, "first"), [])
        session.commit()
        first_id = first.id
        begin_edit(session, conversation_id, first_id)
        run = session.get(ConversationRun, run_id)
        run.status = "succeeded"
        session.commit()
    assert conversation_id not in _pending_candidates(10)
    with SessionLocal() as session:
        item, _ = save_edit(
            session,
            conversation_id,
            first_id,
            _body(profile_id, "first edited", effort="high"),
            [],
        )
        session.commit()
        ordered = list(
            session.query(ConversationFollowUp)
            .filter_by(conversation_id=conversation_id, mode="queue", status="pending")
            .order_by(ConversationFollowUp.queue_position)
        )
        assert [entry.id for entry in ordered] == [first_id]
        assert item.thinking_effort == "high"


def test_cancel_edit_restores_original_server_payload(tmp_path):
    conversation_id, _run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(session, conversation_id, _body(profile_id, "original"), [])
        session.commit()
        begin_edit(session, conversation_id, item.id)
        session.commit()
        restored = cancel_edit(session, conversation_id, item.id)
        session.commit()
        assert restored.status == "pending"
        assert restored.content == "original"


def test_followup_round_trips_composer_text_and_positioned_mentions(tmp_path):
    conversation_id, _run_id, profile_id = _active_conversation(tmp_path)
    mention = ComposerMention(
        start=6,
        end=10,
        label="src",
        reference={"kind": "workspace_path", "path": "src"},
    )
    body = _body(profile_id, "check ").model_copy(
        update={"composer_text": "check @src", "mentions": [mention]}
    )
    with SessionLocal() as session:
        item = create_followup(session, conversation_id, body, [])
        session.commit()
        payload = followup_read(session, item)
        assert payload.composer_text == "check @src"
        assert payload.mentions == [mention]


def test_followup_rejects_invalid_scope_before_entering_queue(tmp_path):
    conversation_id, _run_id, profile_id = _active_conversation(tmp_path)
    body = FollowUpWrite.model_validate(
        {
            **_body(profile_id, "invalid scope").model_dump(),
            "references": [{"kind": "workspace_path", "path": "missing"}],
        }
    )
    with SessionLocal() as session:
        with pytest.raises(ScopeError) as raised:
            create_followup(session, conversation_id, body, [])
        assert raised.value.code == "invalid_workspace_path"
        assert (
            session.query(ConversationFollowUp).filter_by(conversation_id=conversation_id).count()
            == 0
        )


@pytest.mark.asyncio
async def test_guidance_is_consumed_once_without_changing_prefix(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(session, conversation_id, _body(profile_id, "change course"), [])
        run = session.get(ConversationRun, run_id)
        item.mode = "steer"
        item.target_run_id = run.id
        item.target_generation_id = run.generation_id
        session.commit()
    state = ToolLoopState([{"role": "user", "content": "start"}])
    state.prefix_hash = "stable-prefix"
    first = await run_boundary_inputs(run_id, state)
    assert first.ack
    await first.ack()
    second = await run_boundary_inputs(run_id, state)
    assert len(first.messages) == 1
    assert "change course" in str(first.messages[0]["content"])
    assert "下一次响应必须自然说明调整后的工作范围或方向" in str(first.messages[0]["content"])
    assert second.messages == []
    assert state.prefix_hash == "stable-prefix"


@pytest.mark.asyncio
async def test_first_narrative_after_guidance_is_visible_in_message_history(tmp_path):
    conversation_id, run_id, _profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        add_event(
            session,
            run_id,
            "guidance_applied",
            "",
            detail="还要加 transformer",
        )
        session.commit()

    await narrative_observer(run_id)("范围已经调整，接下来把实现扩展到 Transformer。")

    with SessionLocal() as session:
        note = (
            session.query(RunEvent)
            .filter_by(
                run_id=run_id,
                event_type="assistant_note",
            )
            .one()
        )
        assert note.title == ""
        messages = list_messages(conversation_id, session)
        assistant = next(message for message in messages if message.role == "assistant")
        assert [item.content for item in assistant.guidance] == ["还要加 transformer"]


def test_consumed_guidance_keeps_future_history_as_one_complete_turn(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(session, conversation_id, _body(profile_id, "change course"), [])
        run = session.get(ConversationRun, run_id)
        item.mode = "steer"
        item.status = "consumed"
        item.target_run_id = run.id
        run.status = "succeeded"
        user = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        assistant.content = "done"
        assistant.status = "succeeded"
        session.flush()
        turn = run_history_turn(session, run, user, assistant)

    assert [message["role"] for message in turn] == ["user", "assistant"]
    assert "change course" in str(turn[0]["content"])
    ToolContextBuffer(
        [*turn, {"role": "user", "content": "next"}],
        max_context_tokens=10_000,
        max_tool_tokens=5_000,
    )


@pytest.mark.asyncio
async def test_followup_promotion_creates_one_normal_run(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        first = create_followup(session, conversation_id, _body(profile_id, "first"), [])
        old_run = session.get(ConversationRun, run_id)
        old_run.status = "succeeded"
        old_run.stage = "done"
        session.get(Message, old_run.assistant_message_id).content = "done"
        session.get(Message, old_run.assistant_message_id).status = "succeeded"
        session.commit()
        first_id = first.id
    assert await _promote_conversation(conversation_id)
    with SessionLocal() as session:
        first = session.get(ConversationFollowUp, first_id)
        promoted = session.get(ConversationRun, first.promoted_run_id)
        assert first.status == "consumed"
        assert promoted.status == "queued"
        assert promoted.thinking_effort == "low"
        assert session.get(Message, promoted.user_message_id).content == "first"
    assert not await _promote_conversation(conversation_id)


@pytest.mark.asyncio
async def test_steer_resumes_waiting_run_and_uses_current_run_config(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(
            session,
            conversation_id,
            _body(profile_id, "guide", effort="max"),
            [],
        )
        run = session.get(ConversationRun, run_id)
        run.status = "waiting_task"
        run.stage = "waiting_task"
        run.thinking_effort = "low"
        session.commit()
        generation_id = run.generation_id
        item_id = item.id
    with SessionLocal() as session:
        steered = steer_run(
            run_id,
            SteerCreate(followup_id=item_id, generation_id=generation_id),
            session,
        )
        run = session.get(ConversationRun, run_id)
        assert steered.mode == "steer"
        assert run.status == "queued"
        assert run.thinking_effort == "low"
        listed = list_followups(conversation_id, session)
        assert [item.id for item in listed] == [item_id]
        assert listed[0].mode == "steer"
        with pytest.raises(FollowUpConflict) as raised:
            create_followup(session, conversation_id, _body(profile_id, "too soon"), [])
        assert raised.value.code == "FOLLOWUP_SLOT_OCCUPIED"
    state = ToolLoopState([{"role": "user", "content": "start"}])
    update = await run_boundary_inputs(run_id, state)
    assert "guide" in str(update.messages)
    assert update.ack
    await update.ack()
    with SessionLocal() as session:
        next_item = create_followup(
            session, conversation_id, _body(profile_id, "after guidance"), []
        )
        session.commit()
        assert next_item.status == "pending"


def test_steer_keeps_a_running_task_alive_until_the_next_boundary(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(
            session,
            conversation_id,
            _body(profile_id, "stop current work"),
            [],
        )
        session.commit()
        steer_run(
            run_id,
            SteerCreate(followup_id=item.id, generation_id=item.generation_id),
            session,
        )
        run = session.get(ConversationRun, run_id)
        assert run.status == "running"
        assert run.current_activity != "已收到用户引导，等待继续"


def test_manual_shell_run_rejects_steer(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(
            session,
            conversation_id,
            _body(profile_id, "do something else"),
            [],
        )
        run = session.get(ConversationRun, run_id)
        run.run_kind = "manual_shell"
        session.commit()

        with pytest.raises(HTTPException) as raised:
            steer_run(
                run_id,
                SteerCreate(followup_id=item.id, generation_id=item.generation_id),
                session,
            )

    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == "STEER_UNSUPPORTED"


def test_terminal_run_returns_unapplied_guidance_to_queue(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    with SessionLocal() as session:
        item = create_followup(
            session,
            conversation_id,
            _body(profile_id, "preserve this message"),
            [],
        )
        item.mode = "steer"
        item.target_run_id = run_id
        item.target_generation_id = item.generation_id
        session.get(ConversationRun, run_id).status = "failed"
        session.commit()
        item_id = item.id

    with SessionLocal() as session:
        recover_orphaned_guidance(session)
        session.commit()
        item = session.get(ConversationFollowUp, item_id)
        assert item.mode == "queue"
        assert item.status == "editing"
        assert item.target_run_id is None
        assert item.target_generation_id is None
    assert conversation_id not in _pending_candidates(10)
    with SessionLocal() as session:
        save_edit(
            session,
            conversation_id,
            item_id,
            _body(profile_id, "confirmed message"),
            [],
        )
        session.commit()
        item = session.get(ConversationFollowUp, item_id)
        assert item.target_run_id is None
        assert item.target_generation_id is None
    assert conversation_id in _pending_candidates(10)


def test_edit_reuses_uploaded_attachment_and_only_stores_new_file(tmp_path):
    conversation_id, _run_id, profile_id = _active_conversation(tmp_path)
    first_file = _staged(tmp_path, 1, b"first")
    with SessionLocal() as session:
        body = _body(profile_id, "with files").model_copy(update={"attachment_ordinals": [1]})
        item = create_followup(session, conversation_id, body, [first_file])
        session.commit()
        existing = followup_attachments(session, item.id)[0]
        item_id, attachment_id = item.id, existing.id
        begin_edit(session, conversation_id, item.id)
        session.commit()
    second_file = _staged(tmp_path, 1, b"second")
    with SessionLocal() as session:
        body = _body(profile_id, "edited files").model_copy(
            update={
                "attachment_ordinals": [1],
                "retained_attachments": [RetainedAttachment(id=attachment_id, ordinal=2)],
            }
        )
        item, _removed = save_edit(session, conversation_id, item_id, body, [second_file])
        session.commit()
        attachments = followup_attachments(session, item.id)
        assert [entry.ordinal for entry in attachments] == [1, 2]
        assert attachments[1].id == attachment_id
        assert [entry.display_name for entry in attachments] == ["file-1.txt", "file-1.txt"]


def test_steer_cancels_unexecuted_approval_and_clears_pending_batch(tmp_path):
    conversation_id, run_id, profile_id = _active_conversation(tmp_path)
    state = ToolLoopState([{"role": "user", "content": "start"}])
    state.pending_assistant = {"role": "assistant", "content": "", "tool_calls": []}
    state.pending_calls = [
        {"id": "call-1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}
    ]
    state.pending_approvals = [{"call_id": "call-1"}]
    checkpoint = _Checkpoint(
        state=state.to_dict(),
        tool_names=(),
        tool_policy="auto",
        max_rounds=8,
        max_tool_calls=8,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=10000,
    ).model_dump_json()
    with SessionLocal() as session:
        item = create_followup(session, conversation_id, _body(profile_id, "redirect"), [])
        run = session.get(ConversationRun, run_id)
        run.status = "awaiting_approval"
        run.stage = "awaiting_approval"
        run.tool_checkpoint_json = checkpoint
        approval = ToolApproval(
            run_id=run.id,
            call_id="call-1",
            tool_name="shell",
            reason="test",
            rule_key="shell",
        )
        session.add(approval)
        session.commit()
        generation_id, item_id, approval_id = run.generation_id, item.id, approval.id
    with SessionLocal() as session:
        steer_run(
            run_id,
            SteerCreate(followup_id=item_id, generation_id=generation_id),
            session,
        )
        run = session.get(ConversationRun, run_id)
        approval = session.get(ToolApproval, approval_id)
        restored = ToolLoopState.from_dict(json.loads(run.tool_checkpoint_json)["state"])
        assert run.status == "queued"
        assert approval.status == "canceled"
        assert approval.decision == "superseded"
        assert restored.pending_calls == []
        assert restored.pending_approvals == []
