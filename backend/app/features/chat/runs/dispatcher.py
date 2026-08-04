from __future__ import annotations

import asyncio
import logging

from app.persistence.database import SessionLocal
from app.persistence.models import ModelProfile
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.checkpoints import create_terminal_checkpoint
from app.features.chat.runs.lifecycle import fail_run, finish_run_cancellation
from app.features.chat.runs.service import process_chat_run
from app.features.chat.runs.manual_shell import process_manual_shell_run
from app.runtime.tools.model_stream import GUIDANCE_INTERRUPT


logger = logging.getLogger(__name__)


async def process_conversation_run(run_id: str) -> None:
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run:
                return
            if run.run_kind == "agent":
                profile = session.get(ModelProfile, run.model_profile_id)
                if not profile or not profile.is_enabled:
                    raise RuntimeError("运行使用的模型已禁用")
            elif run.run_kind != "manual_shell":
                raise RuntimeError(f"未知的会话运行类型：{run.run_kind}")
        if run.run_kind == "manual_shell":
            await process_manual_shell_run(run_id)
        elif run.run_kind == "agent":
            await process_chat_run(run_id)
    except asyncio.CancelledError as exc:
        if exc.args != (GUIDANCE_INTERRUPT,):
            finish_run_cancellation(run_id)
    except Exception as exc:
        logger.exception("Conversation run failed", extra={"run_id": run_id})
        fail_run(run_id, exc)
    finally:
        await create_terminal_checkpoint(run_id)
