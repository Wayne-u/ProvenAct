from fastapi import APIRouter

from .conversation_routes import router as conversation_router
from .document_routes import router as document_router
from .evaluation_routes import router as evaluation_router
from .knowledge_routes import router as knowledge_router
from .model_routes import router as model_router
from .web_sources import assert_public_web_url as _assert_public_web_url

router = APIRouter()
router.include_router(model_router)
router.include_router(knowledge_router)
router.include_router(document_router)
router.include_router(evaluation_router)
router.include_router(conversation_router)

__all__ = ["_assert_public_web_url", "router"]
