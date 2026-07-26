from typing import Literal


PermissionMode = Literal["ask", "auto", "full_access"]
DEFAULT_PERMISSION_MODE: PermissionMode = "auto"


def doom_loop_action(
    mode: PermissionMode,
    configured: Literal["allow", "ask", "deny"],
) -> Literal["allow", "ask", "deny"]:
    if configured != "ask" or mode == "ask":
        return configured
    return "allow" if mode == "full_access" else "deny"
