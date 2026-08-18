import base64
from pathlib import Path

import pytest

from app.features.tools.image_view import image_view_tool
from app.features.tools.workspace_tools import chat_workspace_tools
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.mark.asyncio
async def test_view_image_returns_visual_model_content(tmp_path: Path):
    (tmp_path / "screen.png").write_bytes(PNG)
    workspace = Workspace.open(str(tmp_path))
    runtime = ToolRuntime(ToolRegistry([image_view_tool(workspace)]))

    invoked = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare("view_image", {"path": "screen.png"}),
        artifact_call_id="image-call",
    )

    assert invoked.result.visible_payload() == {
        "path": "screen.png",
        "mime_type": "image/png",
        "size_bytes": len(PNG),
    }
    assert invoked.result.model_content[0]["type"] == "text"
    image = invoked.result.model_content[1]
    assert image["type"] == "image_url"
    assert image["image_url"]["url"] == (
        "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
    )


@pytest.mark.asyncio
async def test_view_image_rejects_non_image_file(tmp_path: Path):
    (tmp_path / "screen.png").write_text("not an image", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))
    runtime = ToolRuntime(ToolRegistry([image_view_tool(workspace)]))

    with pytest.raises(ToolFailure, match="不支持的图片格式"):
        await runtime.invoke(
            ToolContext("run"),
            runtime.prepare("view_image", {"path": "screen.png"}),
            artifact_call_id="image-call",
        )


def test_view_image_is_only_exposed_to_visual_models(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))

    assert "view_image" not in {
        spec.name for spec in chat_workspace_tools(workspace, supports_vision=False)
    }
    assert "view_image" in {
        spec.name for spec in chat_workspace_tools(workspace, supports_vision=True)
    }
