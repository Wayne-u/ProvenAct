from __future__ import annotations

import hashlib
from fnmatch import fnmatchcase
from typing import Literal

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.policy import PermissionRequest, PolicyEvaluation


class DoomLoopGuard:
    def __init__(
        self,
        action: Literal["allow", "ask", "deny"],
        granted_patterns: tuple[str, ...] = (),
        policy_hash: str = "",
    ) -> None:
        self.action = action
        self.granted_patterns = granted_patterns
        self.policy_hash = policy_hash

    def evaluate(
        self,
        _context: ToolContext,
        tool_name: str,
        arguments: dict[str, object],
        fingerprint: str,
        occurrence: int,
    ) -> PolicyEvaluation:
        if occurrence < 3 or self.action == "allow":
            return PolicyEvaluation("allow")
        if self.action == "deny":
            return PolicyEvaluation(
                "deny",
                "相同工具调用在本次运行中重复出现",
                failure_code="NO_PROGRESS",
            )
        if any(fnmatchcase(fingerprint, pattern) for pattern in self.granted_patterns):
            return PolicyEvaluation("allow")
        rule_key = hashlib.sha256(f"doom_loop:{fingerprint}".encode()).hexdigest()
        return PolicyEvaluation(
            "approval",
            "相同工具调用即将第三次执行",
            requests=(
                PermissionRequest(
                    "doom_loop",
                    "相同工具调用即将第三次执行",
                    rule_key,
                    patterns=(fingerprint,),
                    always_patterns=(fingerprint,),
                    risk_types=("doom_loop",),
                    details={"tool_name": tool_name, "arguments": arguments},
                ),
            ),
            execution_context={"policy_hash": self.policy_hash} if self.policy_hash else {},
        )
