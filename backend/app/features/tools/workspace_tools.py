from ...runtime.tool_contracts import ToolSpec
from .code_change import apply_patch_tool
from .code_execution import run_tests_tool
from .code_read import code_read_tools


def chat_workspace_tools() -> list[ToolSpec]:
    return [*code_read_tools(), apply_patch_tool(), run_tests_tool()]
