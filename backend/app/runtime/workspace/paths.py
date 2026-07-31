from __future__ import annotations

import hashlib
import ctypes
import os
from dataclasses import dataclass
from pathlib import Path, PurePath


MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024
TRAVERSAL_EXCLUDED_DIRECTORIES = {
    ".git",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}
SENSITIVE_NAMES = {
    ".env",
    ".envrc",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
    "secrets.json",
}
SENSITIVE_DIRECTORIES = {
    ".aws",
    ".azure",
    ".git",
    ".gnupg",
    ".hg",
    ".kube",
    ".ssh",
    ".svn",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
PUBLIC_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


class WorkspacePathError(ValueError):
    pass


def is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return path.is_symlink() or bool(is_junction and is_junction(path))


def _is_unc(path: Path) -> bool:
    return os.name == "nt" and str(path).startswith(("\\\\", "//"))


def is_fixed_drive(path: Path) -> bool:
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    root = f"{path.drive}\\"
    return bool(path.drive) and kernel32.GetDriveTypeW(root) == 3


def _is_protected_root(path: Path) -> bool:
    normalized = Path(os.path.normcase(os.path.normpath(str(path))))
    anchor = Path(os.path.normcase(os.path.normpath(path.anchor)))
    if normalized == anchor:
        return True
    home = Path(os.path.normcase(os.path.normpath(str(Path.home().resolve()))))
    if normalized == home:
        return True
    if os.name != "nt":
        return normalized in {Path("/etc"), Path("/usr"), Path("/var")}

    protected_trees = {
        value
        for name in ("SystemRoot", "ProgramData", "ProgramFiles", "ProgramFiles(x86)")
        if (value := os.environ.get(name))
    }
    protected_exact = {
        value for name in ("PUBLIC",) if (value := os.environ.get(name))
    }
    protected_exact.add(str(home.parent))
    for value in protected_trees:
        candidate = Path(os.path.normcase(os.path.normpath(value)))
        if normalized == candidate or candidate in normalized.parents:
            return True
    return normalized in {
        Path(os.path.normcase(os.path.normpath(value))) for value in protected_exact
    }


@dataclass(frozen=True)
class Workspace:
    root: Path
    workspace_id: str

    @classmethod
    def open(cls, value: str) -> "Workspace":
        requested = Path(value).expanduser()
        if not requested.is_absolute() or _is_unc(requested):
            raise WorkspacePathError("工作区必须是本机绝对目录")
        if not is_fixed_drive(requested):
            raise WorkspacePathError("首版只支持本地固定磁盘")
        try:
            root = requested.resolve(strict=True)
        except OSError as exc:
            raise WorkspacePathError("工作区目录不存在或不可访问") from exc
        if not root.is_dir():
            raise WorkspacePathError("工作区目录不存在")
        if _is_protected_root(root):
            raise WorkspacePathError("磁盘根目录、系统目录或用户主目录不能作为工作区")
        root_parts = {part.casefold() for part in root.parts}
        forbidden_ancestors = SENSITIVE_DIRECTORIES | {".git", ".hg", ".svn"}
        if cls.is_sensitive(root.name) or root_parts.intersection(forbidden_ancestors):
            raise WorkspacePathError("敏感目录不能作为工作区")
        identifier = hashlib.sha256(str(root).casefold().encode("utf-8")).hexdigest()[:16]
        return cls(root, identifier)

    @classmethod
    def reopen(cls, canonical_root: str) -> "Workspace":
        workspace = cls.open(canonical_root)
        expected = os.path.normcase(os.path.normpath(canonical_root))
        actual = os.path.normcase(os.path.normpath(str(workspace.root)))
        if actual != expected:
            raise WorkspacePathError("工作区 canonical 根路径已发生变化")
        return workspace

    def resolve(self, relative: str, *, require_file: bool = False) -> Path:
        self.validate_relative(relative)
        try:
            candidate = (self.root / Path(relative)).resolve(strict=True)
        except OSError as exc:
            raise WorkspacePathError("路径不存在或不可访问") from exc
        if candidate != self.root and self.root not in candidate.parents:
            raise WorkspacePathError("路径超出工作区")
        if require_file and not candidate.is_file():
            raise WorkspacePathError("目标不是文件")
        return candidate

    def validate_relative(self, relative: str) -> str:
        raw = PurePath(relative)
        if not relative or raw.is_absolute() or ".." in raw.parts:
            raise WorkspacePathError("path 必须是工作区内相对路径")
        if self.is_sensitive(relative):
            raise WorkspacePathError("敏感路径不可访问")
        return Path(relative).as_posix()

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    @staticmethod
    def is_sensitive(relative: str) -> bool:
        parts = [part.casefold() for part in PurePath(relative).parts]
        if any(part in SENSITIVE_DIRECTORIES for part in parts):
            return True
        name = parts[-1] if parts else ""
        return (
            name in SENSITIVE_NAMES
            or (name.startswith(".env.") and name not in PUBLIC_ENV_TEMPLATES)
            or "credential" in name
            or name.endswith((".secret", ".token"))
            or Path(name).suffix.casefold() in SENSITIVE_SUFFIXES
        )

    @staticmethod
    def is_traversal_excluded(relative: str) -> bool:
        parts = [part.casefold() for part in PurePath(relative).parts]
        return any(part in TRAVERSAL_EXCLUDED_DIRECTORIES for part in parts)


def read_text_file(path: Path) -> tuple[str, str]:
    size = path.stat().st_size
    if size > MAX_TEXT_FILE_BYTES:
        raise WorkspacePathError("文件超过 2 MiB 上限")
    content = path.read_bytes()
    if b"\x00" in content:
        raise WorkspacePathError("二进制文件不可读取")
    if b"PRIVATE KEY-----" in content[:16_384]:
        raise WorkspacePathError("私钥文件不可读取")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise WorkspacePathError("文件不是 UTF-8 文本") from exc
    return text, hashlib.sha256(content).hexdigest()


def validate_text_content(text: str) -> bytes:
    content = text.encode("utf-8")
    if len(content) > MAX_TEXT_FILE_BYTES:
        raise WorkspacePathError("文件超过 2 MiB 上限")
    if b"PRIVATE KEY-----" in content[:16_384]:
        raise WorkspacePathError("私钥内容不可写入")
    return content
