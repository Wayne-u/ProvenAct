from __future__ import annotations

import re

from app.runtime.execution.shell_models import ShellCommandPlan, ShellPlan


_READ_ONLY_COMMANDS = {
    "?",
    "cd",
    "chdir",
    "compare-object",
    "convertfrom-csv",
    "convertfrom-json",
    "convertfrom-stringdata",
    "convertfrom-xml",
    "convertto-csv",
    "convertto-json",
    "convertto-stringdata",
    "convertto-xml",
    "dir",
    "echo",
    "findstr",
    "findstr.exe",
    "format-custom",
    "format-list",
    "format-table",
    "format-wide",
    "gc",
    "gci",
    "get-alias",
    "get-childitem",
    "get-command",
    "get-content",
    "get-culture",
    "get-date",
    "get-filehash",
    "get-history",
    "get-host",
    "get-item",
    "get-itemproperty",
    "get-location",
    "get-member",
    "get-process",
    "get-psdrive",
    "get-psprovider",
    "get-random",
    "get-service",
    "get-timezone",
    "get-uiculture",
    "get-unique",
    "gi",
    "group",
    "group-object",
    "ls",
    "measure",
    "measure-object",
    "out-host",
    "out-string",
    "pwd",
    "resolve-path",
    "select",
    "select-object",
    "select-string",
    "set-location",
    "sl",
    "sort",
    "sort-object",
    "split-path",
    "start-sleep",
    "test-connection",
    "test-path",
    "type",
    "where",
    "where-object",
    "where.exe",
    "write-debug",
    "write-error",
    "write-host",
    "write-information",
    "write-output",
    "write-verbose",
    "write-warning",
}
_READ_ONLY_CONNECTORS = {"AndAnd", "OrOr", "Pipe", "Semi"}
_RG_NAMES = {"rg", "rg.exe"}
_RG_EXECUTION_FLAGS = {"--pre", "--hostname-bin"}
_FD_NAMES = {"fd", "fd.exe"}
_FD_EXECUTION_FLAGS = {"--exec", "--exec-batch", "-x", "-X"}
_GIT_NAMES = {"git", "git.exe"}
_GIT_READ_SUBCOMMANDS = {
    "blame",
    "describe",
    "diff",
    "grep",
    "log",
    "ls-files",
    "name-rev",
    "rev-parse",
    "shortlog",
    "show",
}
_GIT_UNSAFE_GLOBAL_FLAGS = {
    "-c",
    "--config-env",
    "--exec-path",
    "--git-dir",
    "--namespace",
    "--super-prefix",
    "--work-tree",
}
_UNSAFE_LANGUAGE_FORMS = (
    re.compile(
        r"(?i)\$(?:env|global|script):[a-z_][a-z0-9_]*\s*(?:=|\+=|-=|\+\+|--)"
    ),
    re.compile(r"(?i)\]\s*::\s*[a-z_][a-z0-9_]*\s*\("),
    re.compile(r"(?i)\.[a-z_][a-z0-9_]*\s*\("),
    re.compile(r"(?im)^\s*(?:class|filter|function)\s+"),
    re.compile(r"(?im)^\s*(?:using\s+module|#requires\s+-modules?)\b"),
)


def _has_option(arguments: list[str], options: set[str]) -> bool:
    return any(
        argument.casefold() in options
        or any(argument.casefold().startswith(f"{option}=") for option in options)
        for argument in arguments
    )


def _git_is_read_only(command: ShellCommandPlan) -> bool:
    arguments = [argument.casefold() for argument in command.arguments]
    if _has_option(arguments, _GIT_UNSAFE_GLOBAL_FLAGS):
        return False
    subcommand = next((item for item in arguments if not item.startswith("-")), "")
    return subcommand in _GIT_READ_SUBCOMMANDS


def _command_is_read_only(command: ShellCommandPlan) -> bool:
    if (
        command.opaque
        or command.redirections
        or any(path.write for path in command.paths)
        or command.invocation_operator not in {"Unknown", ""}
    ):
        return False
    name = command.name.casefold()
    if name in _READ_ONLY_COMMANDS:
        return True
    if name in _RG_NAMES:
        return not _has_option(command.arguments, _RG_EXECUTION_FLAGS)
    if name in _FD_NAMES:
        return not _has_option(command.arguments, _FD_EXECUTION_FLAGS)
    if name in _GIT_NAMES:
        return _git_is_read_only(command)
    return False


def is_strictly_read_only(plan: ShellPlan) -> bool:
    if (
        plan.opaque
        or not plan.commands
        or any(pattern.search(plan.command) for pattern in _UNSAFE_LANGUAGE_FORMS)
        or any(connector.kind not in _READ_ONLY_CONNECTORS for connector in plan.connectors)
    ):
        return False
    return all(_command_is_read_only(command) for command in plan.commands)
