from ...runtime.tool_contracts import ToolSpec
from ...runtime.workspace.paths import Workspace
from .code_change import apply_patch_tool
from .code_read import code_read_tools
from .shell import shell_tool


def chat_workspace_tools(
    workspace: Workspace,
    *,
    shell_enabled: bool,
) -> list[ToolSpec]:
    tools = [
        *code_read_tools(workspace),
        apply_patch_tool(workspace),
    ]
    if shell_enabled:
        tools.append(shell_tool(workspace))
    return tools
