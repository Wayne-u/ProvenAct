from fastapi import APIRouter

from .document_routes import router as document_router
from .evaluation_routes import router as evaluation_router
from .knowledge_routes import router as knowledge_router
from .runtime_routes import router as runtime_router
from .source_routes import router as source_router

router = APIRouter()
router.include_router(runtime_router)
router.include_router(knowledge_router)
router.include_router(document_router)
router.include_router(source_router)
router.include_router(evaluation_router)
