from fastapi import APIRouter

from .approvals import router as approvals_router
from .attachments import router as attachments_router
from .conversations import router as conversations_router
from .runs import router as runs_router
from .manual_shell import router as manual_shell_router
from .workspace_changes import router as workspace_changes_router
from app.features.chat.followups.api import router as followups_router


router = APIRouter()
router.include_router(attachments_router)
router.include_router(runs_router)
router.include_router(manual_shell_router)
router.include_router(workspace_changes_router)
router.include_router(followups_router)
router.include_router(conversations_router)
router.include_router(approvals_router)
