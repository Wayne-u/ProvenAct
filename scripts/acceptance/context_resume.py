from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from acceptance.context_environment import backup_database


def acceptance_state(root: Path, resume: Path | None) -> tuple[Path, dict]:
    if resume:
        output = resume.resolve()
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        result["status"] = "running"
        for key in ("error", "traceback", "finished_at"):
            result.pop(key, None)
    else:
        stamp = datetime.now(timezone.utc).strftime("context-refactor-%Y%m%dT%H%M%SZ")
        output = root / "data" / "acceptance" / stamp
        output.mkdir(parents=True, exist_ok=False)
        (output / "workspaces").mkdir()
        backup_database(
            root / "data" / "metadata.db",
            output / "runtime" / "data" / "metadata.db",
        )
        result = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "business_prompt": "用c++写一个深度学习框架，要求能进行mlp cnn trans",
            "output_dir": str(output),
            "status": "running",
            "profiles": [],
            "conversations": [],
        }
    runtime = output / "runtime"
    os.environ.update(
        {
            "RAG_DATA_DIR": str(runtime / "data"),
            "RAG_PRIVATE_STATE_DIR": str(runtime / "private-state"),
            "RAG_WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
            "RAG_ALLOWED_HOSTS": "localhost,127.0.0.1",
            "RAG_AUTO_START": "false",
        }
    )
    return output, result


def unrecorded_head(record: dict) -> tuple[str, str, str, str] | None:
    from app.features.chat.runs.models import ConversationRun
    from app.persistence.database import SessionLocal
    from app.persistence.models import Conversation, Message

    recorded = {
        *(turn["run_id"] for turn in record["turns"]),
        *(item["run_id"] for item in record.get("external_interruptions", [])),
        *(item["run_id"] for item in record.get("failed_attempts", [])),
        *record.get("ignored_run_ids", []),
    }
    with SessionLocal() as session:
        conversation = session.get(Conversation, record["conversation_id"])
        run = (
            session.get(ConversationRun, conversation.active_head_run_id)
            if conversation and conversation.active_head_run_id
            else None
        )
        if not run or run.id in recorded:
            return None
        user = session.get(Message, run.user_message_id)
        if run.status == "failed" and "避免重复副作用" in (run.error or ""):
            record.setdefault("external_interruptions", []).append(
                {"run_id": run.id, "status": run.status, "error": run.error}
            )
            return None
        if run.status == "failed":
            record.setdefault("failed_attempts", []).append(
                {"run_id": run.id, "status": run.status, "error": run.error}
            )
            return None
        return run.id, user.content, run.status, run.error or ""


def conversation_head_run_id(conversation_id: str) -> str:
    from app.persistence.database import SessionLocal
    from app.persistence.models import Conversation

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        if not conversation or not conversation.active_head_run_id:
            raise RuntimeError("Fork 会话缺少基线 Head Run")
        return conversation.active_head_run_id
