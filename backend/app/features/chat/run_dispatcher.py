from __future__ import annotations

import asyncio
import logging

from ...persistence.database import SessionLocal
from ...persistence.models import ModelProfile
from .models import ConversationRun
from .run_lifecycle import fail_run, finish_run_cancellation
from .service import process_chat_run


logger = logging.getLogger(__name__)


async def process_conversation_run(run_id: str) -> None:
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            profile = session.get(ModelProfile, run.model_profile_id) if run else None
            if run and (not profile or not profile.is_enabled):
                raise RuntimeError("运行使用的模型已禁用")
            mode = run.mode if run else None
        if mode == "chat":
            await process_chat_run(run_id)
        elif mode == "deep_research":
            from ..research.scheduler import process_research_run

            await process_research_run(run_id)
    except asyncio.CancelledError:
        finish_run_cancellation(run_id)
    except Exception as exc:
        logger.exception("Conversation run failed", extra={"run_id": run_id})
        fail_run(run_id, exc)
