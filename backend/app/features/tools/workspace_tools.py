from ...runtime.tool_contracts import ToolSpec
from .code_change import apply_patch_tool
from .code_execution import run_tests_tool
from .code_read import code_read_tools
from .command_execution import execute_command_tool


def chat_workspace_tools() -> list[ToolSpec]:
    return [
        *code_read_tools(),
        apply_patch_tool(),
        run_tests_tool(),
        execute_command_tool(),
    ]
