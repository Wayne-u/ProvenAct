import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.features.chat.approval_routes import decide_tool_approval, reset_tool_grants
from app.features.chat.models import (
    ConversationPermissionGrant,
    ConversationRun,
    ToolApproval,
)
from app.features.chat.router import cancel_run
from app.features.chat.run_cleanup import delete_conversation_runs
from app.features.chat.schemas import ToolApprovalDecision
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace


def _awaiting_run(tmp_path: Path, approval_count: int = 1) -> dict[str, object]:
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"approval-race-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="approval-race",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="approval-race",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(
            conversation_id=conversation.id,
            role="user",
            content="执行命令",
            status="succeeded",
        )
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="",
            status="running",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="awaiting_approval",
            stage="awaiting_approval",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            shell_policy_hash="a" * 64,
            tool_checkpoint_json='{"pending_calls":[]}',
        )
        session.add(run)
        session.flush()
        approvals = [
            ToolApproval(
                run_id=run.id,
                call_id=f"call-{index}",
                tool_name="shell",
                rule_key=f"rule-{index}",
                reason="并发审批",
            )
            for index in range(approval_count)
        ]
        session.add_all(approvals)
        session.commit()
        return {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
            "run": run.id,
            "approvals": [item.id for item in approvals],
        }


def _cleanup(ids: dict[str, object]) -> None:
    conversation_id = str(ids["conversation"])
    with SessionLocal() as session:
        delete_conversation_runs(session, [conversation_id])
        session.execute(delete(Message).where(Message.conversation_id == conversation_id))
        session.execute(delete(Conversation).where(Conversation.id == conversation_id))
        session.execute(delete(Project).where(Project.id == str(ids["project"])))
        session.execute(
            delete(ModelProfile).where(ModelProfile.id == str(ids["profile"]))
        )
        session.commit()


def _decide(barrier: Barrier, run_id: str, approval_id: str, decision: str) -> str:
    barrier.wait()
    with SessionLocal() as session:
        try:
            result = decide_tool_approval(
                run_id,
                approval_id,
                ToolApprovalDecision(decision=decision),
                session,
            )
            return result.status
        except HTTPException as exc:
            return f"http-{exc.status_code}"


def test_duplicate_approval_decisions_have_exactly_one_winner(tmp_path: Path):
    ids = _awaiting_run(tmp_path)
    approval_id = str(ids["approvals"][0])
    barrier = Barrier(2)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda decision: _decide(
                    barrier,
                    str(ids["run"]),
                    approval_id,
                    decision,
                ),
                ("once", "reject"),
            ))

        assert sorted(results) == ["http-409", "queued"]
        with SessionLocal() as session:
            approval = session.get(ToolApproval, approval_id)
            assert approval.status in {"approved", "rejected"}
            assert session.get(ConversationRun, str(ids["run"])).status == "queued"
    finally:
        _cleanup(ids)


def test_independent_approvals_can_resolve_concurrently(tmp_path: Path):
    ids = _awaiting_run(tmp_path, approval_count=2)
    barrier = Barrier(2)
    approval_ids = [str(item) for item in ids["approvals"]]
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda approval_id: _decide(
                    barrier,
                    str(ids["run"]),
                    approval_id,
                    "once",
                ),
                approval_ids,
            ))

        assert sorted(results) == ["awaiting_approval", "queued"]
        with SessionLocal() as session:
            assert all(
                session.get(ToolApproval, approval_id).status == "approved"
                for approval_id in approval_ids
            )
            assert session.get(ConversationRun, str(ids["run"])).status == "queued"
    finally:
        _cleanup(ids)


def test_approval_and_cancel_are_serialized_without_server_error(tmp_path: Path):
    ids = _awaiting_run(tmp_path)
    approval_id = str(ids["approvals"][0])
    barrier = Barrier(2)

    def cancel() -> str:
        barrier.wait()
        with SessionLocal() as session:
            try:
                return cancel_run(str(ids["run"]), session).status
            except HTTPException as exc:
                return f"http-{exc.status_code}"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            approval_future = executor.submit(
                _decide,
                barrier,
                str(ids["run"]),
                approval_id,
                "once",
            )
            cancel_future = executor.submit(cancel)
            results = {approval_future.result(), cancel_future.result()}

        assert "canceled" in results
        assert results <= {"queued", "canceled", "http-409"}
        with SessionLocal() as session:
            run = session.get(ConversationRun, str(ids["run"]))
            approval = session.get(ToolApproval, approval_id)
            assert run.status == "canceled"
            assert approval.status in {"approved", "canceled"}
    finally:
        _cleanup(ids)


def test_conversation_approval_persists_and_reset_clears_scoped_grants(tmp_path: Path):
    ids = _awaiting_run(tmp_path)
    approval_id = str(ids["approvals"][0])
    try:
        with SessionLocal() as session:
            approval = session.get(ToolApproval, approval_id)
            approval.details_json = json.dumps(
                {
                    "permission_requests": [
                        {
                            "permission": "shell",
                            "always_patterns": ["python demo.py", "python demo.py *"],
                        },
                        {
                            "permission": "shell",
                            "always_patterns": [],
                        },
                        {
                            "permission": "external_directory_read",
                            "always_patterns": ["C:/outside/module.py"],
                        },
                    ],
                    "execution_context": {"policy_hash": "a" * 64},
                }
            )
            session.commit()
        with SessionLocal() as session:
            result = decide_tool_approval(
                str(ids["run"]),
                approval_id,
                ToolApprovalDecision(decision="conversation"),
                session,
            )
            assert result.status == "queued"
        with SessionLocal() as session:
            grants = list(
                session.scalars(
                    select(ConversationPermissionGrant).where(
                        ConversationPermissionGrant.conversation_id
                        == str(ids["conversation"])
                    )
                )
            )
            assert {item.pattern for item in grants} == {
                "python demo.py",
                "python demo.py *",
                "C:/outside/module.py",
            }
            assert all(item.policy_hash == "a" * 64 for item in grants)
            reset_tool_grants(str(ids["conversation"]), session)
        with SessionLocal() as session:
            assert not session.scalar(
                select(ConversationPermissionGrant).where(
                    ConversationPermissionGrant.conversation_id
                    == str(ids["conversation"])
                )
            )
    finally:
        _cleanup(ids)


def test_conversation_approval_rejects_mismatched_policy_snapshot(tmp_path: Path):
    ids = _awaiting_run(tmp_path)
    approval_id = str(ids["approvals"][0])
    try:
        with SessionLocal() as session:
            approval = session.get(ToolApproval, approval_id)
            approval.details_json = json.dumps(
                {
                    "permission_requests": [
                        {"permission": "doom_loop", "always_patterns": ["fingerprint"]}
                    ],
                    "execution_context": {"policy_hash": "b" * 64},
                }
            )
            session.commit()
        with SessionLocal() as session, pytest.raises(HTTPException) as caught:
            decide_tool_approval(
                str(ids["run"]),
                approval_id,
                ToolApprovalDecision(decision="conversation"),
                session,
            )

        assert caught.value.status_code == 422
        with SessionLocal() as session:
            assert session.get(ToolApproval, approval_id).status == "pending"
            assert not session.scalar(
                select(ConversationPermissionGrant).where(
                    ConversationPermissionGrant.conversation_id
                    == str(ids["conversation"])
                )
            )
    finally:
        _cleanup(ids)
