from __future__ import annotations

import hashlib
import re
import shutil
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path

from ...runtime.execution.powershell_analyzer import (
    PowerShellAnalyzer,
    ShellAnalysisError,
    path_access,
)
from ...runtime.execution.shell_models import ShellPathAccess
from ...runtime.tools.contracts import ToolContext
from ...runtime.tools.policy import PermissionRequest, PolicyEvaluation
from ...runtime.tools.permission_mode import DEFAULT_PERMISSION_MODE, PermissionMode
from ...runtime.tools.runtime import PreparedToolCall
from ...runtime.workspace.paths import Workspace
from ..projects.shell_policy import ShellPolicyDocument, matching_action


_CREDENTIAL_ARGUMENT = re.compile(
    r"(?i)(?:--?(?:api[-_]?key|access[-_]?token|auth[-_]?token|password|passwd|secret|credential)"
    r"(?:\s+|=)|\$env:[A-Z0-9_]*(?:KEY|TOKEN|PASSWORD|SECRET|CREDENTIAL)[A-Z0-9_]*\s*=)"
)
_POLICY_PATH = re.compile(r"(?i)(?:^|[\\/])\.my-rag[\\/]permissions\.json(?:$|[\s'\"])")
_POLICY_READ_COMMANDS = {"cat", "gc", "get-content", "get-item", "gi", "test-path"}
_PATH_TOOLS = {"read_file", "search_code", "edit_file", "run_skill_script"}
_NETWORK_COMMANDS = {
    "curl",
    "ftp",
    "gh",
    "invoke-restmethod",
    "invoke-webrequest",
    "irm",
    "iwr",
    "scp",
    "sftp",
    "ssh",
    "test-netconnection",
    "tnc",
    "wget",
}
_NETWORK_SUBCOMMANDS = {
    "git": {"clone", "fetch", "ls-remote", "pull", "push", "submodule"},
    "npm": {"audit", "info", "install", "publish", "search", "update", "view"},
    "pip": {"download", "index", "install"},
}


def _rule_key(permission: str, policy_hash: str, patterns: tuple[str, ...]) -> str:
    material = f"{permission}\0{policy_hash}\0" + "\0".join(patterns)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _tool_paths(workspace: Workspace, prepared: PreparedToolCall) -> list[ShellPathAccess]:
    name = prepared.spec.name
    if name not in _PATH_TOOLS:
        return []
    arguments = prepared.arguments
    if name == "run_skill_script":
        values = []
        for value in arguments.get("arguments") or []:
            text = str(value)
            if text.startswith("@workspace/"):
                values.append(text.removeprefix("@workspace/"))
            elif Path(text).is_absolute():
                values.append(text)
    else:
        values = [str(arguments.get("path") or "")]
    write = name == "edit_file"
    return [path_access(workspace, workspace.root, value, write=write) for value in values]


def _command_name(value: str) -> str:
    name = Path(value).name.casefold()
    for suffix in (".exe", ".cmd", ".bat"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _modifies_package_environment(command) -> bool:
    name = _command_name(command.name)
    arguments = [item.casefold() for item in command.arguments]
    mutations = {"install", "uninstall"}
    if re.fullmatch(r"pip(?:\d+(?:\.\d+)*)?", name):
        return bool(mutations.intersection(arguments))
    if name == "py" or re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", name):
        pip_module = next(
            (
                index
                for index in range(len(arguments) - 1)
                if arguments[index : index + 2] == ["-m", "pip"]
            ),
            None,
        )
        return pip_module is not None and bool(
            mutations.intersection(arguments[pip_module + 2 :])
        )
    return name == "npm" and bool(
        {"add", "ci", "i", "install", "remove", "uninstall", "update"}.intersection(
            arguments
        )
    )


def _uses_network(command) -> bool:
    name = _command_name(command.name)
    if name in _NETWORK_COMMANDS:
        return True
    arguments = [item.casefold() for item in command.arguments]
    if name == "py" or re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", name):
        for index in range(len(arguments) - 1):
            if arguments[index : index + 2] == ["-m", "pip"]:
                return bool(
                    _NETWORK_SUBCOMMANDS["pip"].intersection(arguments[index + 2 :])
                )
        return False
    if re.fullmatch(r"pip(?:\d+(?:\.\d+)*)?", name):
        name = "pip"
    return bool(_NETWORK_SUBCOMMANDS.get(name, set()).intersection(arguments))


def _project_local_package_environment(
    workspace: Workspace,
    command,
) -> bool:
    arguments = [item.casefold() for item in command.arguments]
    if any(item in {"-g", "--global", "--user"} for item in arguments):
        return False
    if _command_name(command.name) == "npm":
        return not any(path.external and path.write for path in command.paths)
    executable = Path(command.name.strip("'\""))
    if not executable.is_absolute() and len(executable.parts) == 1:
        resolved = shutil.which(command.name)
        if not resolved:
            return False
        executable = Path(resolved)
    elif not executable.is_absolute():
        executable = workspace.root / command.cwd / executable
    try:
        executable = executable.resolve(strict=True)
    except OSError:
        return False
    return executable == workspace.root or workspace.root in executable.parents


def _network_target(prepared: PreparedToolCall) -> str:
    arguments = prepared.arguments
    if prepared.spec.name == "web_fetch":
        return str(arguments.get("url") or "")
    return str(arguments.get("query") or "")


def _path_always_patterns(path: ShellPathAccess) -> tuple[str, ...]:
    target = Path(path.resolved)
    if target.is_dir():
        return path.resolved, f"{path.resolved.rstrip('/')}/*"
    return (path.resolved,)


class ShellPermissionPolicy:
    def __init__(
        self,
        workspace: Workspace,
        policy: ShellPolicyDocument,
        policy_hash: str,
        grants: dict[str, tuple[str, ...]] | None = None,
        permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
        shell_available: bool = True,
    ) -> None:
        self.workspace = workspace
        self.policy = policy
        self.policy_hash = policy_hash
        self.permission_mode = permission_mode
        self.grants = grants or {}
        self.shell_available = shell_available
        self.analyzer = PowerShellAnalyzer()

    def _granted(self, permission: str, value: str) -> bool:
        return any(
            fnmatchcase(value.casefold(), pattern.casefold())
            for pattern in self.grants.get(permission, ())
        )

    def _request(
        self,
        permission: str,
        reason: str,
        value: str,
        *,
        always_patterns: tuple[str, ...],
        risk_types: tuple[str, ...],
        targets: tuple[str, ...] = (),
        details: dict[str, object] | None = None,
    ) -> PermissionRequest:
        patterns = (value,)
        return PermissionRequest(
            permission,
            reason,
            _rule_key(permission, self.policy_hash, patterns),
            patterns=patterns,
            always_patterns=always_patterns,
            risk_types=risk_types,
            targets=targets,
            details=details or {},
        )

    async def evaluate(
        self,
        _context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyEvaluation:
        if prepared.spec.name == "shell" and not self.shell_available:
            return PolicyEvaluation(
                "deny",
                "Shell 权限文件无效；修复 .my-rag/permissions.json 后重新创建 Run",
                failure_code="CAPABILITY_UNAVAILABLE",
            )
        arguments = prepared.arguments
        requests: list[PermissionRequest] = []
        denied: list[str] = []
        paths: list[ShellPathAccess]
        execution_context: dict[str, object] = {
            "policy_hash": self.policy_hash,
            "permission_mode": self.permission_mode,
            "normalized_arguments": arguments,
        }
        if (
            self.permission_mode == "ask"
            and "network_read" in prepared.spec.capabilities
        ):
            target = _network_target(prepared)
            requests.append(
                self._request(
                    "network_access",
                    "当前权限模式要求在使用互联网前确认",
                    target or prepared.spec.name,
                    always_patterns=(),
                    risk_types=("network_access",),
                    targets=(target,) if target else (),
                    details={"tool": prepared.spec.name},
                )
            )
        if prepared.spec.name == "shell":
            try:
                plan = await self.analyzer.analyze(
                    self.workspace,
                    str(arguments["command"]),
                    str(arguments.get("cwd") or "."),
                )
            except ShellAnalysisError as exc:
                return PolicyEvaluation("deny", str(exc))
            execution_context.update(
                shell_plan=plan.model_dump(mode="json"),
                plan_sha256=plan.plan_sha256,
            )
            paths = plan.paths
            hard_denial = self._hard_denial(plan)
            for command in plan.commands:
                action, matched = matching_action(self.policy.permission.shell, command.text)
                if action == "deny":
                    denied.append(f"Shell 规则拒绝子命令：{command.text}")
                    continue
                if self.permission_mode == "ask" and _uses_network(command):
                    requests.append(
                        self._request(
                            "network_access",
                            "当前权限模式要求在使用互联网前确认",
                            command.text,
                            always_patterns=(),
                            risk_types=("network_access",),
                            details={"command": command.text, "cwd": command.cwd},
                        )
                    )
                if _modifies_package_environment(command) and (
                    self.permission_mode == "ask"
                    or (
                        self.permission_mode == "auto"
                        and not _project_local_package_environment(self.workspace, command)
                    )
                ):
                    requests.append(
                        self._request(
                            "environment_modify",
                            "命令将修改 Python 或 Node 包环境",
                            command.text,
                            always_patterns=(),
                            risk_types=("environment_mutation",),
                            details={
                                "command": command.text,
                                "cwd": command.cwd,
                                "matched_rule": matched,
                            },
                        )
                    )
                    continue
                must_ask = (
                    self.permission_mode != "full_access"
                    and (command.opaque or action != "allow")
                )
                if not must_ask or (not command.opaque and self._granted("shell", command.text)):
                    continue
                always = (
                    ()
                    if command.opaque
                    else tuple(dict.fromkeys((command.text, command.always_pattern)))
                )
                requests.append(
                    self._request(
                        "shell",
                        "子命令无法自动授权" if command.opaque else "Shell 规则要求询问",
                        command.text,
                        always_patterns=tuple(item for item in always if item),
                        risk_types=("opaque_execution",) if command.opaque else ("shell_rule",),
                        details={
                            "command": command.text,
                            "cwd": command.cwd,
                            "matched_rule": matched,
                            "opaque": command.opaque,
                            "review_reasons": command.review_reasons,
                        },
                    )
                )
        else:
            paths = _tool_paths(self.workspace, prepared)
            hard_denial = self._hard_path_denial(paths, "工具")
            if prepared.spec.name == "run_skill_script" and self.permission_mode == "ask":
                requests.append(
                    self._request(
                        "skill_script_execute",
                        "当前 Skill 将执行其自带的 Python 脚本",
                        str(arguments.get("path") or ""),
                        always_patterns=(),
                        risk_types=("skill_script_execution",),
                        details={
                            "path": arguments.get("path"),
                            "arguments": arguments.get("arguments") or [],
                        },
                    )
                )
        execution_context["external_paths"] = [
            path.model_dump(mode="json") for path in paths if path.external
        ]
        if hard_denial:
            return PolicyEvaluation("deny", hard_denial, execution_context=execution_context)

        external_paths = {(path.resolved, path.write): path for path in paths if path.external}
        for (resolved, write), path in external_paths.items():
            permission = "external_directory_write" if write else "external_directory_read"
            action, matched = matching_action(
                getattr(self.policy.permission, permission),
                resolved,
            )
            if action == "deny":
                denied.append(f"外部路径规则拒绝：{resolved}")
            elif (
                (self.permission_mode == "ask" and write)
                or (
                    self.permission_mode == "auto"
                    and write
                    and action != "allow"
                    and not self._granted(permission, resolved)
                )
            ):
                always_patterns = (
                    ()
                    if self.permission_mode == "ask"
                    else _path_always_patterns(path)
                )
                requests.append(
                    self._request(
                        permission,
                        (
                            "本次调用将写入项目工作区之外的路径"
                            if write
                            else "本次调用将读取项目工作区之外的路径"
                        ),
                        resolved,
                        always_patterns=always_patterns,
                        risk_types=("outside_workspace",),
                        targets=(resolved,),
                        details={"matched_rule": matched, "write": write},
                    )
                )

        if denied:
            return PolicyEvaluation("deny", "；".join(denied), execution_context=execution_context)
        if requests:
            reasons = list(dict.fromkeys(request.reason for request in requests))
            return PolicyEvaluation(
                "approval",
                "；".join(reasons),
                tuple(requests),
                execution_context,
            )
        return PolicyEvaluation("allow", execution_context=execution_context)

    @staticmethod
    def _hard_denial(plan) -> str:
        if _CREDENTIAL_ARGUMENT.search(plan.command):
            return "Shell 命令不能包含凭据或密钥参数"
        path_denial = ShellPermissionPolicy._hard_path_denial(plan.paths, "Shell")
        if path_denial:
            return path_denial
        if _POLICY_PATH.search(plan.command) and any(
            command.name.casefold() not in _POLICY_READ_COMMANDS
            for command in plan.commands
            if _POLICY_PATH.search(command.text)
        ):
            return "Shell 不能直接修改 .my-rag/permissions.json"
        return ""

    @staticmethod
    def _hard_path_denial(paths: list[ShellPathAccess], source: str) -> str:
        if any(path.sensitive for path in paths):
            return f"{source}不能访问敏感路径"
        if any(path.policy_file and path.write for path in paths):
            return f"{source}不能直接修改 .my-rag/permissions.json"
        return ""


def group_conversation_grants(rows) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        if row.pattern not in grouped[row.permission]:
            grouped[row.permission].append(row.pattern)
    return {permission: tuple(patterns) for permission, patterns in grouped.items()}
