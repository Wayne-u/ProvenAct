from typing import TYPE_CHECKING

from ...runtime.tools.contracts import ToolSpec
from ...runtime.workspace.paths import Workspace
from ..skills.tools import skill_file_binding
from .code_change import edit_file_tool
from .code_read import code_read_tools
from .shell import shell_tool
from .shell_tasks import shell_task_tools
from .tool_output import tool_output_tool

if TYPE_CHECKING:
    from ...runtime.tools.mutations import MutationRecorder


def chat_workspace_tools(
    workspace: Workspace,
    *,
    skill_run_id: str = "",
    mutation_recorder: "MutationRecorder | None" = None,
) -> list[ToolSpec]:
    return [
        *code_read_tools(
            workspace,
            skill_file_binding=skill_file_binding(skill_run_id),
        ),
        tool_output_tool(),
        edit_file_tool(workspace),
        shell_tool(workspace, mutation_recorder),
        *shell_task_tools(),
    ]
