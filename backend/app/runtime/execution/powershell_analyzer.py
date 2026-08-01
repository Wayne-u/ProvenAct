from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from .command_executor import CommandExecutor, CommandRequest
from .shell_models import ShellCommandPlan, ShellConnector, ShellPathAccess, ShellPlan
from .powershell_parser import PARSER_SCRIPT
from .trusted_programs import resolve_trusted_executable
from ..workspace.paths import Workspace


MAX_SHELL_COMMAND_CHARS = 100_000

READ_COMMANDS = {
    "cat",
    "dir",
    "gc",
    "get-childitem",
    "get-content",
    "get-item",
    "get-itemproperty",
    "gi",
    "gci",
    "ls",
    "test-path",
}
WRITE_COMMANDS = {
    "add-content",
    "clear-content",
    "del",
    "erase",
    "mkdir",
    "new-item",
    "ni",
    "out-file",
    "remove-item",
    "rename-item",
    "ri",
    "rm",
    "sc",
    "set-content",
    "set-itemproperty",
}
COPY_COMMANDS = {"copy", "copy-item", "cp", "cpi"}
MOVE_COMMANDS = {"move", "move-item", "mi", "mv", "rename", "ren"}
LOCATION_COMMANDS = {"cd", "chdir", "set-location", "sl"}
PATH_PARAMETERS = {"path", "literalpath", "filepath", "targetpath"}
DESTINATION_PARAMETERS = {"destination", "dest", "output", "outfile", "newname"}
COMMAND_PATH_PARAMETERS = {
    "cmake": {"s": False, "b": True, "build": True},
}
NON_PATH_VALUE_PARAMETERS = {
    "encoding",
    "erroraction",
    "exclude",
    "filter",
    "first",
    "include",
    "informationaction",
    "inputobject",
    "itemtype",
    "last",
    "name",
    "outbuffer",
    "outvariable",
    "pipelinevariable",
    "property",
    "skip",
    "stream",
    "value",
    "warningaction",
    "width",
}
POSITIONAL_PATH_LIMITS = {
    "add-content": 1,
    "clear-content": 1,
    "new-item": 1,
    "ni": 1,
    "out-file": 1,
    "sc": 1,
    "set-content": 1,
    "set-itemproperty": 1,
}
OPAQUE_INTERPRETER_FLAGS = {
    "bash": {"-c"},
    "cmd": {"/c", "/k"},
    "cmd.exe": {"/c", "/k"},
    "node": {"-e", "--eval"},
    "node.exe": {"-e", "--eval"},
    "powershell": {"-c", "-command", "-e", "-encodedcommand"},
    "powershell.exe": {"-c", "-command", "-e", "-encodedcommand"},
    "pwsh": {"-c", "-command", "-e", "-encodedcommand"},
    "pwsh.exe": {"-c", "-command", "-e", "-encodedcommand"},
    "py": {"-c"},
    "python": {"-c"},
    "python.exe": {"-c"},
}
CONTROL_ANCESTORS = {
    "CatchClauseAst",
    "DoUntilStatementAst",
    "DoWhileStatementAst",
    "ForEachStatementAst",
    "ForStatementAst",
    "IfStatementAst",
    "ScriptBlockExpressionAst",
    "SubExpressionAst",
    "SwitchStatementAst",
    "TrapStatementAst",
    "TryStatementAst",
    "WhileStatementAst",
}
OPAQUE_COMMANDS = {"iex", "invoke-expression"}
ENCODED_FLAGS = {"-e", "-ec", "-enc", "-encodedcommand"}
AUTO_REVIEWABLE_REASONS = {"control_flow"}
_SAFE_SELECT_CALCULATED_PROPERTY = re.compile(
    r"(?is)^(?:[a-z_][a-z0-9_]*\s*,\s*)*@\{\s*"
    r"(?:n|name)\s*=\s*(['\"])[^'\"\r\n]{1,80}\1\s*;\s*"
    r"(?:e|expression)\s*=\s*\{\s*\[math\]::round\(\s*\$_\."
    r"[a-z_][a-z0-9_]*\s*/\s*(?:1kb|[0-9]+(?:\.[0-9]+)?)\s*,\s*[0-9]+\s*\)\s*\}\s*\}$"
)
_SAFE_WHERE_PREDICATE = re.compile(
    r"(?is)^\{\s*\$_(?:\.[a-z_][a-z0-9_]*)?\s+"
    r"-(?:eq|ne|like|notlike|match|notmatch|contains|notcontains)\s+"
    r"(?:(['\"])[^'\"$`\r\n]{0,240}\1|-?[0-9]+(?:\.[0-9]+)?|\$(?:true|false|null))"
    r"\s*\}$"
)


class ShellAnalysisError(ValueError):
    pass


def normalized_shell_command(command: str) -> str:
    normalized = command.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ShellAnalysisError("Shell command 不能为空")
    if len(normalized) > MAX_SHELL_COMMAND_CHARS:
        raise ShellAnalysisError("Shell command 超过 100000 字符上限")
    if "\x00" in normalized:
        raise ShellAnalysisError("Shell command 不能包含空字符")
    return normalized


def powershell_path(workspace: Workspace) -> Path:
    if os.name != "nt":
        raise ShellAnalysisError("首版 Shell 仅支持 Windows PowerShell 7")
    try:
        return resolve_trusted_executable("pwsh", forbidden_roots=(workspace.root,))
    except FileNotFoundError as exc:
        raise ShellAnalysisError("未找到 PowerShell 7，请安装或配置 pwsh") from exc
    except PermissionError as exc:
        raise ShellAnalysisError(str(exc)) from exc


def _static_arguments(name: str, elements: list[dict[str, Any]]) -> tuple[list[str], bool]:
    arguments: list[str] = []
    opaque = False
    calculated_properties = name.casefold() in {"select-object", "select"}
    where_predicate = name.casefold() in {"where-object", "where", "?"}
    for index, element in enumerate(elements):
        if index == 0:
            continue
        if not element.get("static"):
            text = str(element.get("text") or "")
            if (
                calculated_properties
                and element.get("kind") in {"ArrayLiteralAst", "HashtableAst"}
                and _SAFE_SELECT_CALCULATED_PROPERTY.fullmatch(text)
            ) or (
                where_predicate
                and element.get("kind") == "ScriptBlockExpressionAst"
                and _SAFE_WHERE_PREDICATE.fullmatch(text)
            ):
                arguments.append(text)
                continue
            opaque = True
            arguments.append(text)
            continue
        arguments.append(str(element.get("value") or element.get("text") or ""))
    return arguments, opaque


def _looks_like_path(value: str, cwd: Path) -> bool:
    if (
        not value
        or value.startswith("-")
        or "://" in value
        or "\n" in value
        or "\r" in value
        or len(value) > 1_000
    ):
        return False
    if "$" in value or "`" in value:
        return False
    if re.fullmatch(r"/[A-Za-z?]+", value) and value.casefold() not in {"/dev/null", "/workspace"}:
        return False
    if value.startswith((".", "~", "\\\\", "//")) or any(mark in value for mark in ("/", "\\")):
        return True
    candidate = cwd / value
    return candidate.exists() or bool(Path(value).suffix)


def _argument_paths(
    name: str,
    elements: list[dict[str, Any]],
    cwd: Path,
) -> list[tuple[str, bool]]:
    lowered = name.casefold()
    candidates: list[tuple[str, bool]] = []
    interpreter_flags = OPAQUE_INTERPRETER_FLAGS.get(lowered, set())
    if interpreter_flags and any(
        element.get("static") and str(element.get("value") or "").casefold() in interpreter_flags
        for element in elements
    ):
        return candidates
    positional: list[str] = []
    pending_parameter: tuple[str, bool] | Literal["skip"] | None = None
    command_parameters = COMMAND_PATH_PARAMETERS.get(lowered, {})
    for index, element in enumerate(elements):
        if index == 0:
            continue
        parameter = str(element.get("parameter_name") or "").casefold()
        value = str(element.get("value") or "") if element.get("static") else ""
        if parameter:
            attached = bool(value and value != str(element.get("text") or ""))
            if parameter in command_parameters:
                if attached:
                    candidates.append((value, command_parameters[parameter]))
                else:
                    pending_parameter = (
                        parameter,
                        command_parameters[parameter],
                    )
            elif parameter in PATH_PARAMETERS | DESTINATION_PARAMETERS:
                write = (
                    parameter in DESTINATION_PARAMETERS
                    or lowered in WRITE_COMMANDS
                    or lowered in MOVE_COMMANDS
                )
                if attached:
                    candidates.append((value, write))
                else:
                    pending_parameter = (parameter, write)
            elif parameter in NON_PATH_VALUE_PARAMETERS:
                pending_parameter = None if attached else "skip"
            else:
                pending_parameter = None
            continue
        if not value:
            pending_parameter = None
            continue
        if pending_parameter == "skip":
            pending_parameter = None
            continue
        if isinstance(pending_parameter, tuple):
            candidates.append((value, pending_parameter[1]))
            pending_parameter = None
            continue
        if not value.startswith("-"):
            positional.append(value)

    if lowered in LOCATION_COMMANDS and positional:
        candidates.append((positional[0], False))
    elif lowered in READ_COMMANDS:
        candidates.extend((value, False) for value in positional if _looks_like_path(value, cwd))
    elif lowered in WRITE_COMMANDS:
        limit = POSITIONAL_PATH_LIMITS.get(lowered, len(positional))
        candidates.extend(
            (value, True) for value in positional[:limit] if _looks_like_path(value, cwd)
        )
    elif lowered in COPY_COMMANDS:
        candidates.extend(
            (value, index > 0)
            for index, value in enumerate(positional)
            if _looks_like_path(value, cwd)
        )
    elif lowered in MOVE_COMMANDS:
        candidates.extend((value, True) for value in positional if _looks_like_path(value, cwd))
    else:
        candidates.extend((value, False) for value in positional if _looks_like_path(value, cwd))
    return candidates


def _within(root: Path, candidate: Path) -> bool:
    return candidate == root or root in candidate.parents


def _display_cwd(workspace: Workspace, cwd: Path) -> str:
    return workspace.relative(cwd) if _within(workspace.root, cwd) else cwd.as_posix()


def path_access(
    workspace: Workspace,
    cwd: Path,
    raw: str,
    *,
    write: bool,
) -> ShellPathAccess:
    dialect_path = raw.replace("\\", "/").casefold()
    if (
        dialect_path == "/dev/null"
        or dialect_path == "/workspace"
        or dialect_path.startswith("/workspace/")
    ):
        raise ShellAnalysisError(
            f"PowerShell 不能使用 Unix 路径 {raw}；丢弃输出请使用 $null，项目路径请使用相对路径"
        )
    provider = re.match(r"^([A-Za-z][A-Za-z0-9_-]*):", raw)
    windows_drive = bool(re.match(r"^[A-Za-z]:[\\/]", raw))
    if provider and not windows_drive:
        return ShellPathAccess(
            raw=raw,
            resolved=raw,
            external=True,
            sensitive=provider.group(1).casefold() not in {"env", "variable"},
            write=write,
        )
    expanded = Path(raw).expanduser()
    candidate = expanded if expanded.is_absolute() else cwd / expanded
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        resolved = Path(os.path.abspath(candidate))
    external = not _within(workspace.root, resolved)
    relative = workspace.relative(resolved) if not external else resolved.as_posix()
    sensitive = Workspace.is_sensitive(relative)
    policy_file = (
        relative.replace("\\", "/").casefold().endswith("/.provenact/permissions.json")
        or relative.casefold() == ".provenact/permissions.json"
    )
    return ShellPathAccess(
        raw=raw,
        resolved=resolved.as_posix(),
        external=external,
        sensitive=sensitive,
        write=write,
        policy_file=policy_file,
    )


def _always_pattern(name: str, arguments: list[str], opaque: bool) -> str:
    if opaque:
        return ""
    first = next((item for item in arguments if item and not item.startswith("-")), "")
    return f"{name} {first} *" if first else f"{name} *"


def _automatic_review(reasons: list[str]) -> bool:
    return bool(reasons) and set(reasons) <= AUTO_REVIEWABLE_REASONS


def plan_hash(payload: dict[str, Any]) -> str:
    hashed_payload = {
        **payload,
        "display_command": "",
        "commands": [
            {key: value for key, value in command.items() if key != "review_reasons"}
            for command in payload["commands"]
        ],
    }
    encoded = json.dumps(
        hashed_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class PowerShellAnalyzer:
    async def analyze(
        self,
        workspace: Workspace,
        command: str,
        cwd: str = ".",
    ) -> ShellPlan:
        normalized = normalized_shell_command(command)
        raw_cwd = Path(cwd).expanduser()
        cwd_access = None
        if raw_cwd.is_absolute():
            cwd_access = path_access(workspace, workspace.root, cwd, write=False)
            cwd_path = Path(cwd_access.resolved)
        else:
            try:
                cwd_path = workspace.resolve(cwd)
            except ValueError as exc:
                raise ShellAnalysisError(str(exc)) from exc
        if not cwd_path.is_dir():
            raise ShellAnalysisError("Shell cwd 不是目录")
        shell_path = powershell_path(workspace)
        parsed = await CommandExecutor().run(
            CommandRequest(
                (
                    str(shell_path),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    PARSER_SCRIPT,
                ),
                workspace.root,
                timeout_seconds=10,
                max_output_bytes=4 * 1024 * 1024,
                stdin_bytes=normalized.encode("utf-8"),
            )
        )
        if parsed.timed_out:
            raise ShellAnalysisError("PowerShell command 解析超时")
        if parsed.exit_code != 0:
            detail = parsed.stderr.strip() or "PowerShell AST parser 执行失败"
            raise ShellAnalysisError(detail[-2_000:])
        if parsed.truncated:
            raise ShellAnalysisError("PowerShell AST parser 输出超过上限")
        try:
            payload = json.loads(parsed.stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ShellAnalysisError("PowerShell AST parser 返回无效 JSON") from exc
        errors = payload.get("errors") or []
        if errors:
            messages = "; ".join(str(item.get("message") or "语法错误") for item in errors[:5])
            raise ShellAnalysisError(f"PowerShell command 语法无效：{messages}")
        version = str(payload.get("version") or "")
        try:
            major = int(version.split(".", 1)[0])
        except ValueError as exc:
            raise ShellAnalysisError("无法识别 PowerShell 版本") from exc
        if major < 7:
            raise ShellAnalysisError("Shell 需要 PowerShell 7 或更高版本")
        if payload.get("background_pipelines"):
            raise ShellAnalysisError("Shell 仅支持前台命令，不支持后台运算符 &")

        current_cwd = cwd_path
        command_plans: list[ShellCommandPlan] = []
        all_paths: dict[tuple[str, bool], ShellPathAccess] = {}
        if cwd_access and cwd_access.external:
            all_paths[(cwd_access.resolved.casefold(), False)] = cwd_access
        patterns: list[str] = []
        always_patterns: list[str] = []
        raw_commands = sorted(payload.get("commands") or [], key=lambda item: item.get("start", 0))
        for raw_command in raw_commands:
            text = str(raw_command.get("text") or "").strip()
            name = str(raw_command.get("name") or "").strip()
            elements = list(raw_command.get("elements") or [])
            arguments, element_opaque = _static_arguments(name, elements)
            ancestors = [str(item) for item in raw_command.get("ancestors") or []]
            control_opaque = bool(CONTROL_ANCESTORS.intersection(ancestors))
            lowered = name.casefold()
            encoded = lowered in {"pwsh", "powershell", "powershell.exe", "pwsh.exe"} and any(
                argument.casefold() in ENCODED_FLAGS for argument in arguments
            )
            interpreter = any(
                argument.casefold() in OPAQUE_INTERPRETER_FLAGS.get(lowered, set())
                for argument in arguments
            )
            review_reasons: list[str] = []
            if not name:
                review_reasons.append("dynamic_command")
            if element_opaque:
                review_reasons.append("dynamic_argument")
            if control_opaque:
                review_reasons.append("control_flow")
            if lowered in OPAQUE_COMMANDS:
                review_reasons.append("expression_execution")
            if encoded:
                review_reasons.append("encoded_command")
            if interpreter:
                review_reasons.append("inline_interpreter")
            paths: list[ShellPathAccess] = []
            for raw_path, write in _argument_paths(name, elements, current_cwd):
                access = path_access(workspace, current_cwd, raw_path, write=write)
                paths.append(access)
                all_paths[(access.resolved.casefold(), access.write)] = access
            redirections: list[str] = []
            for redirection in raw_command.get("redirections") or []:
                redirections.append(str(redirection.get("text") or ""))
                if (
                    redirection.get("kind") == "MergingRedirectionAst"
                    and redirection.get("from_stream") == 2
                    and redirection.get("to_stream") == 1
                ):
                    continue
                location = str(redirection.get("location") or "")
                if redirection.get("static") and location.casefold() == "$null":
                    continue
                if redirection.get("static") and location:
                    access = path_access(workspace, current_cwd, location, write=True)
                    paths.append(access)
                    all_paths[(access.resolved.casefold(), True)] = access
                else:
                    review_reasons.append("dynamic_redirection")
            review_reasons = list(dict.fromkeys(review_reasons))
            auto_reviewed = _automatic_review(review_reasons)
            opaque = bool(review_reasons) and not auto_reviewed
            command_plan = ShellCommandPlan(
                text=text,
                name=name,
                start=int(raw_command.get("start") or 0),
                end=int(raw_command.get("end") or 0),
                invocation_operator=str(raw_command.get("invocation_operator") or "Unknown"),
                arguments=arguments,
                cwd=_display_cwd(workspace, current_cwd),
                opaque=opaque,
                review_reasons=review_reasons,
                ancestor_kinds=ancestors,
                redirections=redirections,
                paths=paths,
                always_pattern=_always_pattern(name, arguments, opaque) if name else "",
            )
            command_plans.append(command_plan)
            if text and text not in patterns:
                patterns.append(text)
            always = command_plan.always_pattern
            if always and always not in always_patterns:
                always_patterns.append(always)
            if lowered in LOCATION_COMMANDS and not opaque and paths:
                target = Path(paths[0].resolved)
                if target.is_dir():
                    current_cwd = target

        if not command_plans:
            raise ShellAnalysisError("PowerShell command 未包含可执行命令")
        connectors = [
            ShellConnector.model_validate(item) for item in payload.get("connectors") or []
        ]
        plan_payload = {
            "version": 1,
            "shell_path": shell_path.as_posix(),
            "shell_version": version,
            "command": normalized,
            "display_command": normalized,
            "cwd": _display_cwd(workspace, cwd_path),
            "commands": [item.model_dump(mode="json") for item in command_plans],
            "connectors": [item.model_dump(mode="json") for item in connectors],
            "paths": [item.model_dump(mode="json") for item in all_paths.values()],
            "opaque": any(item.opaque for item in command_plans),
            "patterns": patterns,
            "always_patterns": always_patterns,
        }
        return ShellPlan(**plan_payload, plan_sha256=plan_hash(plan_payload))


def verify_shell_plan(plan: ShellPlan) -> bool:
    payload = plan.model_dump(mode="json", exclude={"plan_sha256"})
    return plan.plan_sha256 == plan_hash(payload)
