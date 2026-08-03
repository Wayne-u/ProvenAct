from fastapi import APIRouter

from ...core.config import get_settings
from .runtime import rag_runtime
from .schemas import RagRuntimeRead, RagRuntimeUpdate

settings = get_settings()
router = APIRouter(tags=["rag"])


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
