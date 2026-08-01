from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ...runtime.workspace.paths import Workspace, WorkspacePathError
from .models import Project


POLICY_RELATIVE_PATH = ".provenact/permissions.json"
MAX_POLICY_BYTES = 128 * 1024
PermissionAction = Literal["allow", "ask", "deny"]


class ShellPermissionRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pattern: str = Field(min_length=1, max_length=1_000)
    action: PermissionAction

    @field_validator("pattern")
    @classmethod
    def reject_control_characters(cls, value: str) -> str:
        if any(ord(character) < 32 for character in value):
            raise ValueError("permission pattern 不能包含控制字符")
        return value


class ShellPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shell: list[ShellPermissionRule] = Field(min_length=1, max_length=200)
    external_directory_read: list[ShellPermissionRule] = Field(min_length=1, max_length=200)
    external_directory_write: list[ShellPermissionRule] = Field(min_length=1, max_length=200)
    doom_loop: PermissionAction


class ShellPolicyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2]
    permission: ShellPermissions


def default_shell_policy() -> ShellPolicyDocument:
    return ShellPolicyDocument(
        version=2,
        permission=ShellPermissions.model_validate(
            {
                "shell": [{"pattern": "*", "action": "allow"}],
                "external_directory_read": [{"pattern": "*", "action": "ask"}],
                "external_directory_write": [{"pattern": "*", "action": "ask"}],
                "doom_loop": "ask",
            }
        ),
    )


def canonical_policy_json(policy: ShellPolicyDocument) -> str:
    return json.dumps(
        policy.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def policy_hash(policy: ShellPolicyDocument) -> str:
    return hashlib.sha256(canonical_policy_json(policy).encode("utf-8")).hexdigest()


def formatted_policy_json(policy: ShellPolicyDocument) -> str:
    return json.dumps(
        policy.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    ) + "\n"


def matching_action(
    rules: list[ShellPermissionRule],
    value: str,
) -> tuple[PermissionAction | None, str]:
    matched: ShellPermissionRule | None = None
    folded_value = value.casefold()
    for rule in rules:
        if fnmatchcase(folded_value, rule.pattern.casefold()):
            matched = rule
    if matched is None:
        return None, ""
    return matched.action, matched.pattern


@dataclass(frozen=True)
class ShellPolicySnapshot:
    source: Literal["default", "file"]
    status: Literal["valid", "invalid"]
    raw: str
    file_sha256: str
    policy_hash: str
    policy: ShellPolicyDocument | None
    errors: tuple[str, ...] = ()


class ShellPolicyFileError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _workspace(project: Project) -> Workspace:
    try:
        workspace = Workspace.reopen(project.root_path)
    except WorkspacePathError as exc:
        raise ShellPolicyFileError(409, "project_root_unavailable", str(exc)) from exc
    if str(workspace.root).casefold() != project.root_key:
        raise ShellPolicyFileError(409, "project_root_changed", "项目目录指向已发生变化")
    return workspace


def _control_directory(workspace: Workspace, *, create: bool) -> Path:
    directory = workspace.root / ".provenact"
    if directory.exists():
        try:
            invalid = directory.is_symlink() or directory.is_junction() or not directory.is_dir()
        except OSError as exc:
            raise ShellPolicyFileError(
                422, "invalid_shell_policy_path", "Shell 配置目录不可访问"
            ) from exc
        if invalid:
            raise ShellPolicyFileError(
                422,
                "invalid_shell_policy_path",
                "Shell 配置目录不能是链接或普通文件",
            )
        return directory
    if not create:
        return directory
    try:
        directory.mkdir()
    except OSError as exc:
        raise ShellPolicyFileError(
            422, "shell_policy_write_failed", "无法创建 Shell 配置目录"
        ) from exc
    return directory


def _policy_path(workspace: Workspace) -> Path:
    return _control_directory(workspace, create=False) / "permissions.json"


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _validation_errors(exc: ValidationError) -> tuple[str, ...]:
    return tuple(
        f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors()
    )


def load_shell_policy(project: Project) -> ShellPolicySnapshot:
    workspace = _workspace(project)
    path = _policy_path(workspace)
    if not path.exists():
        policy = default_shell_policy()
        raw = formatted_policy_json(policy)
        return ShellPolicySnapshot(
            "default",
            "valid",
            raw,
            "",
            policy_hash(policy),
            policy,
        )
    try:
        if path.is_symlink() or path.is_junction() or not path.is_file():
            raise ShellPolicyFileError(
                422,
                "invalid_shell_policy_path",
                "Shell permission 配置必须是项目内普通文件",
            )
        content = path.read_bytes()
    except OSError as exc:
        raise ShellPolicyFileError(
            422,
            "shell_policy_unavailable",
            "Shell permission 配置不可读取",
        ) from exc
    if len(content) > MAX_POLICY_BYTES:
        return ShellPolicySnapshot(
            "file",
            "invalid",
            "",
            _sha256(content),
            "",
            None,
            ("配置文件超过 128 KiB 上限",),
        )
    try:
        raw = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ShellPolicySnapshot(
            "file",
            "invalid",
            "",
            _sha256(content),
            "",
            None,
            ("配置文件必须是 UTF-8 文本",),
        )
    try:
        policy = ShellPolicyDocument.model_validate_json(raw)
    except ValidationError as exc:
        return ShellPolicySnapshot(
            "file",
            "invalid",
            raw,
            _sha256(content),
            "",
            None,
            _validation_errors(exc),
        )
    return ShellPolicySnapshot(
        "file",
        "valid",
        raw,
        _sha256(content),
        policy_hash(policy),
        policy,
    )


def save_shell_policy(
    project: Project,
    policy: ShellPolicyDocument,
    expected_sha256: str,
) -> ShellPolicySnapshot:
    current = load_shell_policy(project)
    if current.file_sha256 != expected_sha256:
        raise ShellPolicyFileError(409, "shell_policy_changed", "Shell 配置已被修改，请刷新")
    workspace = _workspace(project)
    directory = _control_directory(workspace, create=True)
    path = _policy_path(workspace)
    if path.exists() and (path.is_symlink() or path.is_junction() or not path.is_file()):
        raise ShellPolicyFileError(
            422,
            "invalid_shell_policy_path",
            "Shell permission 配置必须是项目内普通文件",
        )
    content = formatted_policy_json(policy).encode("utf-8")
    temporary = directory / f"permissions.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ShellPolicyFileError(
            422, "shell_policy_write_failed", "Shell permission 配置写入失败"
        ) from exc
    return load_shell_policy(project)


def delete_shell_policy(project: Project, expected_sha256: str) -> ShellPolicySnapshot:
    current = load_shell_policy(project)
    if current.file_sha256 != expected_sha256:
        raise ShellPolicyFileError(409, "shell_policy_changed", "Shell 配置已被修改，请刷新")
    if current.source == "default":
        return current
    path = _policy_path(_workspace(project))
    try:
        if path.is_symlink() or path.is_junction() or not path.is_file():
            raise ShellPolicyFileError(
                422,
                "invalid_shell_policy_path",
                "Shell permission 配置必须是项目内普通文件",
            )
        path.unlink()
    except OSError as exc:
        raise ShellPolicyFileError(
            422, "shell_policy_delete_failed", "Shell permission 配置删除失败"
        ) from exc
    return load_shell_policy(project)
