from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from .tool_contracts import ToolContext
from .tool_runtime import PreparedToolCall


PolicyAction = Literal["allow", "deny", "approval"]


@dataclass(frozen=True)
class PermissionRequest:
    permission: str
    reason: str
    rule_key: str
    patterns: tuple[str, ...] = ()
    always_patterns: tuple[str, ...] = ()
    risk_types: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.permission.strip() or not self.rule_key.strip():
            raise ValueError("权限请求必须包含 permission 和 rule_key")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PolicyEvaluation:
    action: PolicyAction
    reason: str = ""
    requests: tuple[PermissionRequest, ...] = ()
    execution_context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.action == "approval" and not self.requests:
            raise ValueError("等待批准的策略评估必须包含权限请求")

    @property
    def rule_key(self) -> str:
        keys = sorted(request.rule_key for request in self.requests)
        if not keys:
            return ""
        if len(keys) == 1:
            return keys[0]
        encoded = json.dumps(keys, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def risk_types(self) -> tuple[str, ...]:
        return tuple(
            sorted({risk for request in self.requests for risk in request.risk_types})
        )

    @property
    def targets(self) -> tuple[str, ...]:
        return tuple(
            sorted({target for request in self.requests for target in request.targets})
        )

    @property
    def details(self) -> dict[str, Any]:
        if not self.requests and not self.execution_context:
            return {}
        details = dict(self.requests[0].details) if len(self.requests) == 1 else {}
        details["permission_requests"] = [request.to_dict() for request in self.requests]
        if self.execution_context:
            details["execution_context"] = self.execution_context
        return details

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "rule_key": self.rule_key,
            "risk_types": self.risk_types,
            "targets": self.targets,
            "details": self.details,
            "requests": [request.to_dict() for request in self.requests],
            "execution_context": self.execution_context,
        }


class ToolPolicy(Protocol):
    def evaluate(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyEvaluation | Awaitable[PolicyEvaluation]: ...


class AllowAllPolicy:
    def evaluate(
        self,
        _context: ToolContext,
        _prepared: PreparedToolCall,
    ) -> PolicyEvaluation:
        return PolicyEvaluation("allow")
