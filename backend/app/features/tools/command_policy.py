from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ...runtime.execution.trusted_programs import is_trusted_executable, resolve_executable
from ...runtime.tool_contracts import ToolContext
from ...runtime.tool_policy import PermissionRequest, PolicyEvaluation
from ...runtime.tool_runtime import PreparedToolCall
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from .command_safety import (
    command_path_targets,
    contains_sensitive_argument,
    is_shell_wrapper,
    program_name,
)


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
SERVICE_PROGRAMS = {"launchctl", "net", "sc", "service", "systemctl", "taskkill"}
SAFE_GIT = {"ls-files", "rev-parse"}
SAFE_GIT_LOG_FLAGS = {
    "--all",
    "--branches",
    "--date-order",
    "--decorate",
    "--first-parent",
    "--merges",
    "--no-decorate",
    "--no-merges",
    "--oneline",
    "--remotes",
    "--reverse",
    "--tags",
    "--topo-order",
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


def _command_arguments(argv: list[str]) -> list[str]:
    value_options = {
        "git": {"-c", "--config-env", "--exec-path", "--git-dir", "--namespace", "--work-tree"},
        "npm": {"--cache", "--prefix", "--userconfig", "--workspace", "-w"},
        "npm.cmd": {"--cache", "--prefix", "--userconfig", "--workspace", "-w"},
    }.get(program_name(argv), set())
    index = 1
    while index < len(argv):
        value = argv[index]
        option = value.split("=", 1)[0].casefold()
        if value == "--":
            return argv[index + 1 :]
        if not value.startswith("-"):
            return argv[index:]
        index += 2 if option in value_options and "=" not in value else 1
    return []


def _subcommand(argv: list[str]) -> str:
    arguments = _command_arguments(argv)
    return arguments[0].casefold() if arguments else ""


def _git_global_options(argv: list[str]) -> list[str]:
    if program_name(argv) != "git":
        return []
    options: list[str] = []
    value_options = {
        "-c",
        "--config-env",
        "--exec-path",
        "--git-dir",
        "--namespace",
        "--work-tree",
    }
    index = 1
    while index < len(argv) and argv[index].startswith("-"):
        value = argv[index]
        options.append(value)
        option = value.split("=", 1)[0].casefold()
        index += 2 if option in value_options and "=" not in value else 1
    return options


def _safe_git_log(argv: list[str]) -> bool:
    arguments = _command_arguments(argv)[1:]
    index = 0
    while index < len(arguments):
        value = arguments[index].casefold()
        if value in {"-n", "--max-count"}:
            index += 1
            if index >= len(arguments) or not arguments[index].isdigit():
                return False
        elif value not in SAFE_GIT_LOG_FLAGS and not value.startswith(
            ("--after=", "--before=", "--max-count=", "--since=", "--until=")
        ):
            return False
        index += 1
    return True


def _safe_git_branch(argv: list[str]) -> bool:
    arguments = _command_arguments(argv)[1:]
    if not arguments or arguments == ["--show-current"]:
        return True
    return arguments[0] in {"-l", "--list"} and all(
        not value.startswith("-") for value in arguments[1:]
    )


def _safe_version_query(program: str, argv: list[str]) -> bool:
    if len(argv) != 2:
        return False
    flag = argv[1]
    allowed = {
        "cmake": {"--version"},
        "ctest": {"--version"},
        "git": {"--version", "-v"},
        "node": {"--version", "-v"},
        "npm": {"--version", "-v"},
        "npm.cmd": {"--version", "-v"},
        "py": {"--version", "-V", "-VV"},
        "pytest": {"--version"},
        "python": {"--version", "-V", "-VV"},
    }
    return flag in allowed.get(program, set())


def _semantic_denial(argv: list[str]) -> str:
    program = program_name(argv)
    subcommand = _subcommand(argv)
    command_arguments = [item.casefold() for item in _command_arguments(argv)]
    raw_arguments = [item.casefold() for item in argv[1:]]
    if (
        program == "git"
        and _git_global_options(argv)
        and not _safe_version_query(program, argv)
    ):
        return "Git 全局作用域和配置参数不能通过通用命令使用；请改用受控 cwd"
    if program in SEARCH_PROGRAMS:
        return "代码搜索和读取必须使用 search_code 或 read_file"
    if program == "git" and subcommand in {"diff", "status"}:
        return "Git 状态与差异必须使用 inspect_repository 或 git_diff"
    if program == "git" and subcommand in {"archive", "cat-file", "grep", "show"}:
        return "Git 中的文件内容必须使用 search_code、read_file 或 git_diff"
    if program == "git" and subcommand == "log" and not _safe_git_log(argv):
        return "Git log 仅允许明确的提交元数据参数，不能读取历史补丁或文件内容"
    python_pytest = program in {"py", "python"} and any(
        raw_arguments[index : index + 2] == ["-m", "pytest"]
        for index in range(len(raw_arguments) - 1)
    )
    npm_test = program in {"npm", "npm.cmd"} and (
        subcommand == "test" or command_arguments[:2] == ["run", "test"]
    )
    if (program in TEST_PROGRAMS and not _safe_version_query(program, argv)) or python_pytest or npm_test:
        return "项目测试必须使用 run_tests"
    python_script = program in {"py", "python", "python3"} and any(
        not item.startswith("-") and item.casefold().endswith(".py")
        for item in raw_arguments
    )
    if python_script:
        return "运行工作区内 Python 文件必须使用 run_python"
    return ""


def _operand_targets(
    argv: list[str], subcommand: str, path_operands: set[str]
) -> list[str]:
    targets: list[str] = []
    consumed_subcommand = False
    for value in argv[1:]:
        if value.startswith("-") or value in path_operands:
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
    if _safe_version_query(program, argv):
        return True
    if program == "git" and subcommand in SAFE_GIT:
        return True
    if program == "git" and subcommand == "log":
        return _safe_git_log(argv)
    if program == "git" and subcommand == "branch":
        return _safe_git_branch(argv)
    return program in {"where", "which"} and len(argv) == 2 and not re.search(r"[/\\]", argv[1])


def _rule_key(
    workspace_id: str,
    risks: set[str],
    program: str,
    subcommand: str,
    argv: list[str],
    cwd: str,
    targets: list[str],
    resolved_program: str,
    timeout_seconds: float,
) -> str:
    payload = json.dumps(
        {
            "workspace_id": workspace_id,
            "risks": sorted(risks),
            "program": program,
            "subcommand": subcommand,
            "argv": argv,
            "cwd": cwd,
            "targets": targets or ["workspace"],
            "resolved_program": resolved_program,
            "timeout_seconds": timeout_seconds,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CommandToolPolicy:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def evaluate(
        self,
        _context: ToolContext,
        prepared: PreparedToolCall,
    ) -> PolicyEvaluation:
        if prepared.spec.name != "execute_command":
            return PolicyEvaluation("allow")
        argv = list(prepared.arguments.get("argv") or [])
        if is_shell_wrapper(argv):
            return PolicyEvaluation("deny", "首版禁止通过 Shell 解释器执行命令字符串")
        if contains_sensitive_argument(argv):
            return PolicyEvaluation("deny", "凭据和认证参数不能通过工具调用传递")
        semantic_denial = _semantic_denial(argv)
        if semantic_denial:
            return PolicyEvaluation("deny", semantic_denial)
        try:
            requested_cwd = str(prepared.arguments.get("cwd") or ".")
            cwd_path = self.workspace.resolve(requested_cwd)
        except WorkspacePathError as exc:
            return PolicyEvaluation("deny", str(exc))
        if not cwd_path.is_dir():
            return PolicyEvaluation("deny", "命令 cwd 不是目录")
        cwd = self.workspace.relative(cwd_path)
        targets, outside, sensitive, path_operands = command_path_targets(
            self.workspace, cwd_path, argv
        )
        if sensitive:
            return PolicyEvaluation("deny", "敏感路径不能通过批准访问")
        program = program_name(argv)
        subcommand = _subcommand(argv)
        risks = _risk_types(program, subcommand, argv)
        resolved_program = resolve_executable(argv[0], cwd=cwd_path)
        trusted_program = bool(
            resolved_program
            and is_trusted_executable(
                resolved_program,
                forbidden_roots=(self.workspace.root,),
            )
        )
        program_is_path = Path(argv[0]).is_absolute() or any(
            mark in argv[0] for mark in ("/", "\\")
        )
        if program_is_path or not trusted_program:
            risks.add("unknown_program")
        known_read_only = _known_read_only(program, subcommand, argv)
        if known_read_only and trusted_program and not program_is_path:
            risks.discard("git_mutation")
        if outside:
            risks.add("outside_workspace")
        if not risks and known_read_only and trusted_program and not program_is_path:
            return PolicyEvaluation("allow")
        if not risks:
            risks.add("unknown_program")
        targets = sorted(
            set([*targets, *_operand_targets(argv, subcommand, path_operands)])
        )
        timeout_seconds = float(prepared.arguments.get("timeout_seconds") or 120)
        rule_key = _rule_key(
            self.workspace.workspace_id,
            risks,
            program,
            subcommand,
            argv,
            cwd,
            targets,
            str(resolved_program or ""),
            timeout_seconds,
        )
        request = PermissionRequest(
            "execute_command",
            "命令需要用户批准",
            rule_key,
            patterns=(json.dumps(argv, ensure_ascii=False),),
            always_patterns=(json.dumps(argv, ensure_ascii=False),),
            risk_types=tuple(sorted(risks)),
            targets=tuple(targets),
            details={
                "argv": argv,
                "cwd": cwd,
                "program": program,
                "subcommand": subcommand,
                "resolved_program": str(resolved_program or ""),
                "timeout_seconds": timeout_seconds,
                "rule_scope": "本次运行内相同完整 argv、程序、超时、风险、cwd 与目标范围",
            },
        )
        return PolicyEvaluation(
            "approval",
            "命令需要用户批准",
            requests=(request,),
        )
