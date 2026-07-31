from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from ...core.config import AGENT_MAX_OUTPUT_TOKENS, get_settings
from ...persistence.database import get_session
from ...persistence.models import Conversation, KnowledgeBase, ModelProfile
from .runtime import rag_runtime
from ..models.client import ModelClient
from ..models.credentials import delete_api_key, read_api_key, save_api_key
from ..models.providers import provider_adapter
from ..models.schemas import ModelProfileCreate, ModelProfileRead, ModelProfileUpdate
from ...version import API_PROTOCOL_VERSION, APP_VERSION
from .schemas import HealthRead, RagRuntimeRead, RagRuntimeUpdate

settings = get_settings()
router = APIRouter(tags=["models"])


def _runtime_read() -> RagRuntimeRead:
    status = rag_runtime.status
    return RagRuntimeRead(
        enabled=status.enabled,
        auto_start=settings.rag_auto_start,
        state=status.state,
        error=status.error,
        embedding_ready=status.embedding_ready,
        reranker_ready=status.reranker_ready,
    )

@router.get("/health", response_model=HealthRead)
async def health(session: Session = Depends(get_session)) -> HealthRead:
    database_ok = bool(session.scalar(text("SELECT 1")))
    chat = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )
    embedding = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "embedding",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )
    local_enabled = session.scalar(
        select(ModelProfile.id).where(
            ModelProfile.is_enabled.is_(True),
            ModelProfile.provider == "ollama",
        )
    )
    rag_status = rag_runtime.status
    return HealthRead(
        app_version=APP_VERSION,
        api_protocol_version=API_PROTOCOL_VERSION,
        status="ok" if database_ok else "error",
        database=database_ok,
        ollama=rag_status.embedding_ready,
        ollama_enabled=bool(local_enabled),
        chat_model=chat.model if chat else "",
        embedding_model=embedding.model if embedding else "",
        rag_state=rag_status.state,
        rag_error=rag_status.error,
        embedding_ready=rag_status.embedding_ready,
        reranker_ready=rag_status.reranker_ready,
        rag_enabled=rag_status.enabled,
        rag_auto_start=settings.rag_auto_start,
    )


@router.get("/rag-runtime", response_model=RagRuntimeRead)
def get_rag_runtime():
    return _runtime_read()


@router.put("/rag-runtime", response_model=RagRuntimeRead)
async def update_rag_runtime(body: RagRuntimeUpdate):
    if body.enabled:
        rag_runtime.start_background()
    else:
        await rag_runtime.disable()
    return _runtime_read()


@router.get("/model-profiles", response_model=list[ModelProfileRead])
def list_profiles(session: Session = Depends(get_session)):
    return list(
        session.scalars(select(ModelProfile).order_by(ModelProfile.kind, ModelProfile.name))
    )


@router.get("/local-models")
async def list_local_models(session: Session = Depends(get_session)):
    profile = session.scalar(select(ModelProfile).where(ModelProfile.base_url.contains(":11434")))
    if not profile:
        return []
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(profile.base_url.rstrip("/") + "/models")
        response.raise_for_status()
    return [item["id"] for item in response.json().get("data", [])]


@router.get("/model-profiles/{profile_id}/api-key")
def get_profile_api_key(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    return {"api_key": read_api_key(profile.api_key_ref) if profile.api_key_ref else ""}


@router.post("/model-profiles", response_model=ModelProfileRead, status_code=201)
async def create_profile(body: ModelProfileCreate, session: Session = Depends(get_session)):
    if body.kind == "embedding" and not body.dimensions:
        raise HTTPException(422, "Embedding 配置必须指定向量维度")
    values = body.model_dump(exclude={"api_key"})
    if body.kind == "chat" and not values.get("context_window"):
        values["context_window"] = 200000
    if body.kind == "chat":
        values["max_output_tokens"] = AGENT_MAX_OUTPUT_TOKENS
    adapter = provider_adapter(body.provider, body.base_url)
    values["base_url"] = adapter.normalize_base_url(body.base_url)
    if "is_enabled" not in body.model_fields_set and adapter.is_local:
        values["is_enabled"] = (
            settings.rag_local_embedding_enabled if body.kind == "embedding" else False
        )
    if values["is_default"] and not values["is_enabled"]:
        raise HTTPException(422, "禁用的模型不能设为默认")
    profile = ModelProfile(**values)
    session.add(profile)
    session.flush()
    api_key = body.api_key.strip() if body.api_key else ""
    if api_key:
        profile.api_key_ref = profile.id
        save_api_key(profile.id, api_key)
    if body.is_default:
        session.execute(
            update(ModelProfile)
            .where(ModelProfile.kind == body.kind, ModelProfile.id != profile.id)
            .values(is_default=False)
        )
    session.commit()
    if profile.kind == "embedding":
        rag_runtime.restart_background()
    return profile


@router.patch("/model-profiles/{profile_id}", response_model=ModelProfileRead)
async def update_profile(
    profile_id: str,
    body: ModelProfileUpdate,
    session: Session = Depends(get_session),
):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    changes = body.model_dump(exclude_unset=True, exclude={"api_key"})
    if profile.kind == "chat" and "context_window" in changes and not changes["context_window"]:
        raise HTTPException(422, "Chat 模型必须配置上下文窗口")
    provider = changes.get("provider", profile.provider)
    base_url = changes.get("base_url", profile.base_url)
    changes["base_url"] = provider_adapter(provider, base_url).normalize_base_url(base_url)
    for key, value in changes.items():
        setattr(profile, key, value)
    if not profile.is_enabled:
        profile.is_default = False
    if body.api_key is not None and body.api_key.strip():
        profile.api_key_ref = profile.id
        save_api_key(profile.id, body.api_key.strip())
    session.commit()
    if profile.kind == "embedding":
        rag_runtime.restart_background()
    return profile


@router.post("/model-profiles/{profile_id}/default", response_model=ModelProfileRead)
async def set_default_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    if not profile.is_enabled:
        raise HTTPException(409, "请先启用该模型")
    session.execute(
        update(ModelProfile).where(ModelProfile.kind == profile.kind).values(is_default=False)
    )
    profile.is_default = True
    session.commit()
    if profile.kind == "embedding":
        rag_runtime.restart_background()
    return profile


@router.post("/model-profiles/{profile_id}/test")
async def test_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    try:
        if profile.kind == "embedding":
            vector = (
                await ModelClient(profile).embeddings(["连接测试"], unload_local=False)
            )[0]
            return {"ok": True, "dimensions": len(vector)}
        answer = await ModelClient(profile).complete(
            [{"role": "user", "content": "只回答 OK"}],
            max_tokens=AGENT_MAX_OUTPUT_TOKENS,
        )
        if not answer.strip():
            raise RuntimeError("模型连接成功，但没有返回正文")
        tools_supported = True
        tool_error = None
        try:
            decision = await ModelClient(profile).tool_decision(
                [{"role": "user", "content": "调用 echo 工具，参数 text 必须为 OK"}],
                [
                    {
                        "type": "function",
                        "function": {
                            "name": "echo",
                            "description": "回显文本",
                            "parameters": {
                                "type": "object",
                                "properties": {"text": {"type": "string"}},
                                "required": ["text"],
                            },
                        },
                    }
                ],
                thinking_effort="off",
                tool_choice="required",
            )
            tools_supported = bool(decision.get("tool_calls"))
        except Exception as exc:
            tools_supported = False
            tool_error = str(exc)[:500]
        return {
            "ok": True,
            "response": answer,
            "tools_supported": tools_supported,
            "tool_error": tool_error,
        }
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.delete("/model-profiles/{profile_id}", status_code=204)
async def remove_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    used = session.scalar(
        select(KnowledgeBase.id).where(KnowledgeBase.embedding_profile_id == profile.id).limit(1)
    )
    used_by_conversation = session.scalar(
        select(Conversation.id).where(Conversation.chat_profile_id == profile.id).limit(1)
    )
    if profile.is_default or used or used_by_conversation:
        raise HTTPException(409, "默认或已被知识库使用的模型配置不能删除")
    delete_api_key(profile.api_key_ref)
    session.delete(profile)
    session.commit()
    if profile.kind == "embedding":
        rag_runtime.restart_background()
