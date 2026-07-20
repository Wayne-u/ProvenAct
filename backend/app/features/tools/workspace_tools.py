from ...runtime.tools.contracts import ToolSpec
from ...runtime.workspace.paths import Workspace
from .code_change import edit_file_tool
from .code_read import code_read_tools
from .shell import shell_tool
from .tool_output import tool_output_tool


def chat_workspace_tools(
    workspace: Workspace,
    *,
    shell_enabled: bool,
) -> list[ToolSpec]:
    tools = [
        *code_read_tools(workspace),
        tool_output_tool(),
        edit_file_tool(workspace),
    ]
    if shell_enabled:
        tools.append(shell_tool(workspace))
    return tools
