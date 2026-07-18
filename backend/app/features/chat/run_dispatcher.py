from __future__ import annotations

import asyncio
import logging

from ...persistence.database import SessionLocal
from ...persistence.models import ModelProfile
from .models import ConversationRun
from .checkpoints import create_terminal_checkpoint
from .run_lifecycle import fail_run, finish_run_cancellation
from .service import process_chat_run


logger = logging.getLogger(__name__)


async def process_conversation_run(run_id: str) -> None:
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run:
                return
            profile = session.get(ModelProfile, run.model_profile_id)
            if not profile or not profile.is_enabled:
                raise RuntimeError("运行使用的模型已禁用")
        await process_chat_run(run_id)
    except asyncio.CancelledError:
        finish_run_cancellation(run_id)
    except Exception as exc:
        logger.exception("Conversation run failed", extra={"run_id": run_id})
        fail_run(run_id, exc)
    finally:
        await create_terminal_checkpoint(run_id)
