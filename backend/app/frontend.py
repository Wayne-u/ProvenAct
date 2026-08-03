from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core.config import PROJECT_ROOT, get_settings


def mount_frontend(app: FastAPI) -> None:
    frontend_dist = PROJECT_ROOT / "frontend" / "dist"
    if not frontend_dist.exists():
        return
    assets = frontend_dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")
    api_prefix = get_settings().api_prefix.strip("/")

    @app.get("/{path:path}")
    def serve_frontend(path: str):
        if path.startswith(f"{api_prefix}/"):
            raise HTTPException(404, "接口不存在")
        root = frontend_dist.resolve()
        requested = (root / path).resolve()
        if requested != root and root not in requested.parents:
            raise HTTPException(404, "页面不存在")
        return FileResponse(requested if requested.is_file() else frontend_dist / "index.html")
