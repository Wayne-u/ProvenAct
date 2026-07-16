from ...runtime.tool_contracts import ToolSpec
from ...runtime.workspace.paths import Workspace
from .code_change import apply_patch_tool
from .code_execution import run_python_tool, run_tests_tool
from .code_read import code_read_tools
from .command_execution import execute_command_tool


def chat_workspace_tools(workspace: Workspace) -> list[ToolSpec]:
    return [
        *code_read_tools(workspace),
        apply_patch_tool(workspace),
        run_python_tool(workspace),
        run_tests_tool(workspace),
        execute_command_tool(workspace),
    ]
