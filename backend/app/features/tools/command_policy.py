from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from ...runtime.tool_contracts import ToolContext
from ...runtime.tool_policy import PolicyDecision
from ...runtime.tool_runtime import PreparedToolCall
from ...runtime.workspace.paths import Workspace, WorkspacePathError


SHELL_PROGRAMS = {"bash", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "sh", "zsh"}
SEARCH_PROGRAMS = {"cat", "findstr", "grep", "rg", "type"}
TEST_PROGRAMS = {"ctest", "pytest"}
INSTALL_PROGRAMS = {"apt", "apt-get", "brew", "choco", "dnf", "pip", "pip3", "winget", "yum"}
NETWORK_PROGRAMS = {"curl", "ftp", "scp", "ssh", "wget"}
DESTRUCTIVE_PROGRAMS = {
    "copy",
    "cp",
    "del",
    "erase",
    "move",
    "mv",
    "rm",
    "rmdir",
    "robocopy",
    "tee",
    "xcopy",
}
PRIVILEGE_PROGRAMS = {"doas", "runas", "sudo"}
SERVICE_PROGRAMS = {"launchctl", "net", "sc", "sc.exe", "service", "systemctl", "taskkill", "taskkill.exe"}
VERSION_FLAGS = {"--version", "-v", "-version", "/?"}
SAFE_GIT = {"log", "ls-files", "rev-parse", "show"}
SENSITIVE_OPTIONS = {
    "--api-key",
    "--apikey",
    "--client-secret",
    "--credential",
    "--credentials",
    "--password",
    "--secret",
    "--token",
}
MUTATING_GIT = {
    "add",
    "branch",
    "checkout",
    "cherry-pick",
    "clean",
    "clone",
    "commit",
    "merge",
    "mv",
    "pull",
    "rebase",
    "reset",
    "restore",
    "revert",
    "rm",
    "stash",
    "switch",
    "tag",
}


def _program(argv: list[str]) -> str:
    return Path(argv[0]).name.casefold()


def _subcommand(argv: list[str]) -> str:
    return next((item.casefold() for item in argv[1:] if not item.startswith("-")), "")


def _shell_wrapper(argv: list[str]) -> bool:
    program = _program(argv)
    flags = {item.casefold() for item in argv[1:]}
    if program in {"cmd", "cmd.exe"}:
        return bool(flags & {"/c", "/k"})
    if program in {"powershell", "powershell.exe", "pwsh"}:
        return bool(flags & {"-c", "-command", "-encodedcommand", "-enc"})
    return program in {"bash", "sh", "zsh"} and "-c" in flags


def _semantic_denial(argv: list[str]) -> str:
    program = _program(argv)
    subcommand = _subcommand(argv)
    if program in SEARCH_PROGRAMS:
        return "代码搜索和读取必须使用 search_code 或 read_file"
    if program == "git" and subcommand in {"diff", "status"}:
        return "Git 状态与差异必须使用 inspect_repository 或 git_diff"
    if program in TEST_PROGRAMS or (program in {"npm", "npm.cmd"} and subcommand == "test"):
        return "项目测试必须使用 run_tests"
    return ""


def _path_targets(workspace: Workspace, argv: list[str]) -> tuple[list[str], bool, bool]:
    targets: list[str] = []
    outside = False
    sensitive = False
    for raw in argv[1:]:
        option = raw.split("=", 1)[0].casefold()
        if option in SENSITIVE_OPTIONS:
            sensitive = True
        value = raw.split("=", 1)[-1] if raw.startswith("-") and "=" in raw else raw
        if not value or value.startswith("-"):
            continue
        if Workspace.is_sensitive(value):
            sensitive = True
        parsed_url = urlparse(value)
        if parsed_url.scheme in {"http", "https"}:
            if parsed_url.username or parsed_url.password:
                sensitive = True
            targets.append(value)
            continue
        looks_like_path = Path(value).is_absolute() or any(mark in value for mark in ("/", "\\"))
        if not looks_like_path:
            continue
        candidate = Path(value)
        resolved = candidate.resolve(strict=False) if candidate.is_absolute() else (
            workspace.root / candidate
        ).resolve(strict=False)
        if resolved == workspace.root or workspace.root in resolved.parents:
            targets.append(workspace.relative(resolved))
        else:
            targets.append(str(resolved))
            outside = True
    return sorted(set(targets)), outside, sensitive


def _operand_targets(argv: list[str], subcommand: str) -> list[str]:
    targets: list[str] = []
    consumed_subcommand = False
    for value in argv[1:]:
        if value.startswith("-"):
            continue
        if not consumed_subcommand and value.casefold() == subcommand:
            consumed_subcommand = True
            continue
        if value not in targets:
            targets.append(value)
    return targets


def _risk_types(program: str, subcommand: str, argv: list[str]) -> set[str]:
    risks: set[str] = set()
    if program in NETWORK_PROGRAMS or (program == "git" and subcommand in {"clone", "fetch", "pull", "push"}):
        risks.add("network")
    if program in INSTALL_PROGRAMS or (program in {"npm", "npm.cmd"} and subcommand in {"ci", "install", "uninstall"}):
        risks.add("installation")
    if program in DESTRUCTIVE_PROGRAMS:
        risks.add("destructive")
    if program == "git" and subcommand in MUTATING_GIT:
        risks.add("git_mutation")
    if program == "git" and subcommand in {"clean", "reset", "restore", "rm"}:
        risks.add("destructive")
    if program == "git" and subcommand in {"push"}:
        risks.add("git_publish")
    if program == "git" and subcommand in {"rebase", "reset"}:
        risks.add("history_rewrite")
    if program in PRIVILEGE_PROGRAMS:
        risks.add("privilege")
    if program in SERVICE_PROGRAMS:
        risks.add("service_control")
    return risks


def _known_read_only(program: str, subcommand: str, argv: list[str]) -> bool:
    if len(argv) == 2 and argv[1].casefold() in VERSION_FLAGS:
        return program in {"cmake", "ctest", "git", "node", "npm", "npm.cmd", "python", "python.exe", "pytest"}
    if program == "git" and subcommand in SAFE_GIT:
        return True
    if program == "git" and subcommand == "branch":
        branch_index = next(
            index for index, value in enumerate(argv) if value.casefold() == "branch"
        )
        return all(value.startswith("-") for value in argv[branch_index + 1 :])
    return program in {"where", "which"} and len(argv) == 2 and not re.search(r"[/\\]", argv[1])


def _rule_key(
    risks: set[str], program: str, subcommand: str, cwd: str, targets: list[str]
) -> str:
    payload = json.dumps(
        {
            "risks": sorted(risks),
            "program": program,
            "subcommand": subcommand,
            "cwd": cwd,
            "targets": targets or ["workspace"],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CommandToolPolicy:
    def evaluate(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyDecision:
        if prepared.spec.name != "execute_command":
            return PolicyDecision("allow")
        argv = list(prepared.arguments.get("argv") or [])
        if _shell_wrapper(argv):
            return PolicyDecision("deny", "首版禁止通过 Shell 解释器执行命令字符串")
        semantic_denial = _semantic_denial(argv)
        if semantic_denial:
            return PolicyDecision("deny", semantic_denial)
        if not context.workspace_root:
            return PolicyDecision("deny", "当前运行未配置工作区")
        try:
            workspace = Workspace.open(context.workspace_root)
            requested_cwd = str(prepared.arguments.get("cwd") or ".")
            cwd = workspace.relative(workspace.resolve(requested_cwd))
        except WorkspacePathError as exc:
            return PolicyDecision("deny", str(exc))
        targets, outside, sensitive = _path_targets(workspace, argv)
        if sensitive:
            return PolicyDecision("deny", "敏感路径不能通过批准访问")
        program = _program(argv)
        subcommand = _subcommand(argv)
        risks = _risk_types(program, subcommand, argv)
        known_read_only = _known_read_only(program, subcommand, argv)
        if known_read_only:
            risks.discard("git_mutation")
        if outside:
            risks.add("outside_workspace")
        if not risks and known_read_only:
            return PolicyDecision("allow")
        if not risks:
            risks.add("unknown_program")
        targets = sorted(set([*targets, *_operand_targets(argv, subcommand)]))
        rule_key = _rule_key(risks, program, subcommand, cwd, targets)
        return PolicyDecision(
            "approval",
            "命令需要用户批准",
            rule_key,
            tuple(sorted(risks)),
            tuple(targets),
            {
                "argv": argv,
                "cwd": cwd,
                "program": program,
                "subcommand": subcommand,
                "rule_scope": "本次运行内相同风险、程序、子命令、cwd 与目标范围",
            },
        )
