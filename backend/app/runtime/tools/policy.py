from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.errors import ToolErrorCode
from app.runtime.tools.prepared import PreparedToolCall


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
    failure_code: ToolErrorCode | None = None

    def __post_init__(self) -> None:
        if self.action == "approval" and not self.requests:
            raise ValueError("等待批准的策略评估必须包含权限请求")
        if self.failure_code and self.action != "deny":
            raise ValueError("只有拒绝决策可以包含 failure_code")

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

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "action": self.action,
            "reason": self.reason,
            "rule_key": self.rule_key,
            "risk_types": self.risk_types,
            "targets": self.targets,
            "requests": [request.to_dict() for request in self.requests],
            "execution_context": self.execution_context,
        }
        if self.failure_code:
            payload["failure_code"] = self.failure_code
        return payload


def merge_policy_evaluations(*evaluations: PolicyEvaluation) -> PolicyEvaluation:
    actions = {evaluation.action for evaluation in evaluations}
    action: PolicyAction = (
        "deny" if "deny" in actions else "approval" if "approval" in actions else "allow"
    )
    requests: dict[str, PermissionRequest] = {}
    execution_context: dict[str, Any] = {}
    reasons: list[str] = []
    failure_code: ToolErrorCode | None = None
    for evaluation in evaluations:
        if evaluation.reason and evaluation.reason not in reasons:
            reasons.append(evaluation.reason)
        for request in evaluation.requests:
            requests.setdefault(request.rule_key, request)
        for key, value in evaluation.execution_context.items():
            if key in execution_context and execution_context[key] != value:
                raise ValueError(f"工具 preflight 上下文冲突：{key}")
            execution_context[key] = value
        if evaluation.action == "deny" and evaluation.failure_code:
            failure_code = failure_code or evaluation.failure_code
    return PolicyEvaluation(
        action,
        "；".join(reasons),
        tuple(requests.values()),
        execution_context,
        failure_code,
    )


def canonical_call_fingerprint(tool_name: str, arguments: dict[str, Any]) -> str:
    payload = json.dumps(
        {"tool": tool_name, "arguments": arguments},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def advance_call_counts(
    calls: list[tuple[str, str, bool]],
    fingerprint_counts: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    counts = dict(fingerprint_counts)
    occurrences: dict[str, int] = {}
    for call_id, fingerprint, mutating in calls:
        occurrence = counts.get(fingerprint, 0) + 1
        occurrences[call_id] = occurrence
        if mutating:
            counts = {fingerprint: occurrence}
        else:
            counts[fingerprint] = occurrence
    return occurrences, counts


class ToolPolicy(Protocol):
    def evaluate(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyEvaluation | Awaitable[PolicyEvaluation]: ...


class ToolCallGuard(Protocol):
    def evaluate(
        self,
        context: ToolContext,
        tool_name: str,
        arguments: dict[str, Any],
        fingerprint: str,
        occurrence: int,
    ) -> PolicyEvaluation | Awaitable[PolicyEvaluation]: ...


class AllowAllPolicy:
    def evaluate(
        self,
        _context: ToolContext,
        _prepared: PreparedToolCall,
    ) -> PolicyEvaluation:
        return PolicyEvaluation("allow")


class AllowAllCallGuard:
    def evaluate(
        self,
        _context: ToolContext,
        _tool_name: str,
        _arguments: dict[str, Any],
        _fingerprint: str,
        _occurrence: int,
    ) -> PolicyEvaluation:
        return PolicyEvaluation("allow")
