from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from ...persistence.models import KnowledgeBase
from ...runtime.rag_runtime import RagUnavailable, rag_runtime
from ..rag.capabilities import retrieval_capability

ToolPolicy = Literal["disabled", "auto", "required"]


@dataclass(frozen=True)
class ChatCapability:
    embedding_configured: bool
    rag_state: str
    tool_policy: ToolPolicy
    folder_ids: tuple[str, ...]
    unavailable_reason: str | None

    @property
    def rag_tools_enabled(self) -> bool:
        return self.tool_policy != "disabled"


def resolve_chat_capability(
    session: Session,
    knowledge_base: KnowledgeBase,
    folder_ids: list[str],
    *,
    require_available: bool = True,
) -> ChatCapability:
    retrieval = retrieval_capability(session, knowledge_base)
    state = rag_runtime.status.state
    if folder_ids and not retrieval.embedding_configured:
        raise RuntimeError("当前文件夹范围需要已配置的知识检索")
    if folder_ids and require_available and not retrieval.can_offer_tools:
        raise RuntimeError("当前文件夹范围需要 RAG，但知识检索当前不可用")
    if folder_ids:
        policy: ToolPolicy = "required"
    elif retrieval.can_offer_tools:
        policy = "auto"
    else:
        policy = "disabled"
    return ChatCapability(
        embedding_configured=retrieval.embedding_configured,
        rag_state=state,
        tool_policy=policy,
        folder_ids=tuple(folder_ids),
        unavailable_reason=retrieval.reason,
    )


async def require_deep_research(
    session: Session, knowledge_base: KnowledgeBase
) -> None:
    retrieval = retrieval_capability(session, knowledge_base)
    if not retrieval.embedding_configured:
        raise RuntimeError("Deep Research 需要已启用的 Embedding")
    try:
        await rag_runtime.wait_ready()
    except RagUnavailable as exc:
        raise RuntimeError(str(exc)) from exc
