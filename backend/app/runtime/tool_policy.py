from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from .tool_contracts import ToolContext
from .tool_runtime import PreparedToolCall


PolicyAction = Literal["allow", "deny", "approval"]


@dataclass(frozen=True)
class PolicyDecision:
    action: PolicyAction
    reason: str = ""
    rule_key: str = ""
    risk_types: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ToolPolicy(Protocol):
    def evaluate(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyDecision: ...


class AllowAllPolicy:
    def evaluate(
        self,
        _context: ToolContext,
        _prepared: PreparedToolCall,
    ) -> PolicyDecision:
        return PolicyDecision("allow")
