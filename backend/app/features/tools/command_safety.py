from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from ...runtime.workspace.paths import Workspace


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
AUTH_VALUE_OPTIONS = {
    "--cert",
    "--cookie",
    "--key",
    "--oauth2-bearer",
    "--pass",
    "--proxy-cert",
    "--proxy-key",
    "--proxy-user",
    "--user",
    "-b",
    "-u",
}
SECRET_ASSIGNMENT = re.compile(
    r"(?:^|[^a-z0-9])(?:credential|signature|token|secret|password|"
    r"api[-_]?key|access[-_]?key|authorization|cookie|sig)"
    r"[\"']?\s*[:=]",
    re.IGNORECASE,
)
MYSQL_CLIENT_PROGRAMS = {
    "mariadb",
    "mariadb-admin",
    "mariadb-binlog",
    "mariadb-check",
    "mariadb-dump",
    "mariadb-import",
    "mariadb-show",
    "mariadb-slap",
    "mysql",
    "mysqladmin",
    "mysqlbinlog",
    "mysqlcheck",
    "mysqldump",
    "mysqlimport",
    "mysqlshow",
    "mysqlslap",
}
REDIS_CLIENT_PROGRAMS = {
    "redis-benchmark",
    "redis-cli",
    "valkey-benchmark",
    "valkey-cli",
}


def program_name(argv: list[str]) -> str:
    name = Path(argv[0]).name.casefold()
    return name[:-4] if name.endswith(".exe") else name


def is_shell_wrapper(argv: list[str]) -> bool:
    program = program_name(argv)
    flags = {item.casefold() for item in argv[1:]}
    if program == "cmd":
        return any(flag.startswith(("/c", "/k")) for flag in flags)
    if program in {"powershell", "pwsh"}:
        return any(
            flag.lstrip("-/").startswith(("c", "e"))
            for flag in flags
            if flag.startswith(("-", "/"))
        )
    if program in {"bash", "dash", "fish", "ksh", "sh", "zsh"}:
        return any(
            flag == "-c" or (flag.startswith("-") and not flag.startswith("--") and "c" in flag[1:])
            for flag in flags
        )
    return program == "wsl"


def _is_secret_name(value: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", value.casefold())
    return normalized == "sig" or normalized.endswith(
        (
            "accesskey",
            "apikey",
            "authorization",
            "cookie",
            "credential",
            "password",
            "secret",
            "signature",
            "token",
        )
    )


def contains_sensitive_argument(argv: list[str]) -> bool:
    program = program_name(argv)
    if program == "sshpass":
        return True
    container_login = program in {"docker", "podman"} and any(
        value.casefold() == "login" for value in argv[1:]
    )
    for index, raw in enumerate(argv[1:], start=1):
        if program in MYSQL_CLIENT_PROGRAMS and (
            raw == "-p" or (raw.startswith("-p") and len(raw) > 2)
        ):
            return True
        if program in REDIS_CLIENT_PROGRAMS and (
            raw == "-a" or (raw.startswith("-a") and len(raw) > 2)
        ):
            return True
        if program == "sqlcmd" and (
            raw == "-P" or (raw.startswith("-P") and len(raw) > 2)
        ):
            return True
        if container_login and (
            raw == "-p" or (raw.startswith("-p") and len(raw) > 2)
        ):
            return True
        if SECRET_ASSIGNMENT.search(raw):
            return True
        folded = raw.casefold()
        option = folded.split("=", 1)[0]
        if option in SENSITIVE_OPTIONS or option in AUTH_VALUE_OPTIONS:
            return True
        if raw.startswith("-u") and not raw.startswith("--") and len(raw) > 2:
            return True

        header = ""
        if option in {"--header", "--proxy-header", "-h"}:
            if "=" in raw:
                header = raw.split("=", 1)[1]
            elif index + 1 < len(argv):
                header = argv[index + 1]
        elif raw.startswith("-H") and len(raw) > 2:
            header = raw[2:]
        if header and _is_secret_name(header.split(":", 1)[0]):
            return True

        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            if parsed.username or parsed.password:
                return True
            if any(_is_secret_name(name) for name, _ in parse_qsl(parsed.query)):
                return True
    return False


def _curl_file_references(argv: list[str]) -> list[tuple[str, str]]:
    references = [
        (raw, raw[1:])
        for raw in argv[1:]
        if raw.startswith("@") and len(raw) > 1
    ]
    if program_name(argv) != "curl":
        return references

    direct_options = {"--config", "--upload-file", "-K", "-T"}
    indirect_options = {
        "--data",
        "--data-ascii",
        "--data-binary",
        "--data-urlencode",
        "--form",
        "--header",
        "--proxy-header",
        "-d",
        "-F",
        "-H",
    }
    index = 1
    while index < len(argv):
        raw = argv[index]
        option = raw.split("=", 1)[0]
        short_option = raw[:2] if len(raw) > 2 else ""
        recognized = (
            option
            if option in direct_options | indirect_options
            else short_option if short_option in direct_options | indirect_options else ""
        )
        value = ""
        if recognized:
            option = recognized
            if recognized == short_option:
                value = raw[2:]
            elif "=" in raw:
                value = raw.split("=", 1)[1]
            elif index + 1 < len(argv):
                index += 1
                value = argv[index]
        if value:
            path = value if option in direct_options else ""
            if option == "--data-urlencode" and "@" in value:
                path = value.rsplit("@", 1)[1]
            elif not path:
                candidate = value.split("=", 1)[-1]
                if candidate.startswith(("@", "<")):
                    path = candidate[1:]
            if path and path != "-":
                references.append((raw, path))
        index += 1
    return references


def command_path_targets(
    workspace: Workspace,
    cwd: Path,
    argv: list[str],
) -> tuple[list[str], bool, bool, set[str]]:
    targets: list[str] = []
    outside = False
    sensitive = False
    path_operands: set[str] = set()

    def record_path(raw: str, value: str) -> None:
        nonlocal outside, sensitive
        path_operands.add(raw)
        if Workspace.is_sensitive(value):
            sensitive = True
        candidate = Path(value)
        resolved = candidate.resolve(strict=False) if candidate.is_absolute() else (
            cwd / candidate
        ).resolve(strict=False)
        if resolved == workspace.root or workspace.root in resolved.parents:
            targets.append(workspace.relative(resolved))
        else:
            targets.append(str(resolved))
            outside = True

    forced_references = _curl_file_references(argv)
    forced_raw = {raw for raw, _value in forced_references}
    for raw, value in forced_references:
        record_path(raw, value)

    for raw in argv:
        if raw in forced_raw:
            continue
        value = raw.split("=", 1)[-1] if raw.startswith("-") and "=" in raw else raw
        if not value or value.startswith("-"):
            continue
        if Workspace.is_sensitive(value):
            sensitive = True
        parsed_url = urlparse(value)
        if parsed_url.scheme in {"http", "https"}:
            targets.append(value)
            continue
        looks_like_path = Path(value).is_absolute() or any(mark in value for mark in ("/", "\\"))
        if looks_like_path:
            record_path(raw, value)
    return sorted(set(targets)), outside, sensitive, path_operands
