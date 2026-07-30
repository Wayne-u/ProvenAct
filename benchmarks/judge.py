from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def complete(
    profile_id: str,
    prompt: str,
    *,
    max_tokens: int = 8_000,
    thinking_effort: str = "off",
) -> tuple[str, dict]:
    backend = str(ROOT / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from sqlalchemy import select

    from app.features.models.client import ModelClient
    from app.persistence.database import SessionLocal
    from app.persistence.models import ModelProfile

    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(ModelProfile.id == profile_id)
        )
        if profile is None:
            raise RuntimeError(f"Judge 模型配置不存在: {profile_id}")
        session.expunge(profile)
    return asyncio.run(
        ModelClient(profile).complete_with_usage(
            [{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=max_tokens,
            thinking_enabled=thinking_effort != "off",
            thinking_effort=(
                "medium" if thinking_effort == "off" else thinking_effort
            ),
        )
    )


def parse_json_response(text: str) -> dict:
    stripped = text.strip()
    if stripped.startswith("```json"):
        stripped = stripped[7:]
    elif stripped.startswith("```"):
        stripped = stripped[3:]
    if stripped.endswith("```"):
        stripped = stripped[:-3]
    value = json.loads(stripped.strip())
    if not isinstance(value, dict):
        raise ValueError("Judge 必须返回 JSON 对象")
    return value
