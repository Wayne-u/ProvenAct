from fastapi import APIRouter, HTTPException, Query

from app.runtime.workspace.browser import browse_directories, local_roots
from app.runtime.workspace.paths import WorkspacePathError


router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.get("/roots")
def get_workspace_roots() -> dict[str, list[str]]:
    return {"roots": local_roots()}


@router.get("/browse")
def browse_workspace(path: str = Query(min_length=1, max_length=1000)) -> dict[str, object]:
    try:
        return browse_directories(path)
    except (OSError, WorkspacePathError) as exc:
        raise HTTPException(422, str(exc)) from exc
