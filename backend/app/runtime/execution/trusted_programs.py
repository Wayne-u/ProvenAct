from __future__ import annotations

import os
import sys
from pathlib import Path


def _path_extensions() -> tuple[str, ...]:
    if os.name != "nt":
        return ("",)
    raw = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    return tuple(dict.fromkeys(item.casefold() for item in raw.split(";") if item))


def _candidate_names(program: str) -> tuple[str, ...]:
    if os.name != "nt" or Path(program).suffix:
        return (program,)
    return tuple(f"{program}{extension}" for extension in _path_extensions())


def _resolved_file(path: Path) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file():
        return None
    if os.name != "nt" and not os.access(resolved, os.X_OK):
        return None
    return resolved


def _path_candidates(program: str):
    for raw_directory in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_directory:
            continue
        directory = Path(raw_directory)
        if not directory.is_absolute():
            continue
        for name in _candidate_names(program):
            resolved = _resolved_file(directory / name)
            if resolved is not None:
                yield resolved


def resolve_executable(program: str, *, cwd: Path | None = None) -> Path | None:
    """Resolve an executable without ever searching the command cwd implicitly."""
    if Path(program).is_absolute() or any(mark in program for mark in ("/", "\\")):
        candidate = Path(program)
        if not candidate.is_absolute():
            if cwd is None:
                return None
            candidate = cwd / candidate
        return _resolved_file(candidate)

    return next(_path_candidates(program), None)


def _trusted_roots() -> tuple[Path, ...]:
    raw_roots: list[str] = []
    if os.name == "nt":
        for name in ("SYSTEMROOT", "ProgramFiles", "ProgramFiles(x86)"):
            value = os.environ.get(name)
            if value:
                raw_roots.append(value)
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\GitForWindows",
            ) as key:
                install_path, _kind = winreg.QueryValueEx(key, "InstallPath")
            if install_path:
                raw_roots.append(str(install_path))
        except (FileNotFoundError, OSError):
            pass
    else:
        raw_roots.extend(("/bin", "/usr/bin", "/usr/sbin", "/sbin", "/usr/local/bin"))
    roots: list[Path] = []
    for value in raw_roots:
        try:
            root = Path(value).resolve()
        except OSError:
            continue
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def is_trusted_executable(
    path: Path,
    *,
    forbidden_roots: tuple[Path, ...] = (),
) -> bool:
    resolved = path.resolve()
    if any(
        resolved == root.resolve() or root.resolve() in resolved.parents
        for root in forbidden_roots
    ):
        return False
    if resolved == Path(sys.executable).resolve():
        return True
    return any(resolved == root or root in resolved.parents for root in _trusted_roots())


def resolve_trusted_executable(
    program: str,
    *,
    forbidden_roots: tuple[Path, ...] = (),
) -> Path:
    if Path(program).is_absolute() or any(mark in program for mark in ("/", "\\")):
        resolved = resolve_executable(program)
        if resolved is None:
            raise FileNotFoundError(program)
        if not is_trusted_executable(resolved, forbidden_roots=forbidden_roots):
            raise PermissionError(f"程序不在可信系统目录：{resolved}")
        return resolved

    first_untrusted: Path | None = None
    for resolved in _path_candidates(program):
        if is_trusted_executable(resolved, forbidden_roots=forbidden_roots):
            return resolved
        first_untrusted = first_untrusted or resolved
    if first_untrusted is not None:
        raise PermissionError(f"程序不在可信系统目录：{first_untrusted}")
    raise FileNotFoundError(program)


def resolved_argv(argv: tuple[str, ...], cwd: Path) -> tuple[str, ...]:
    resolved = resolve_executable(argv[0], cwd=cwd)
    if resolved is None:
        raise FileNotFoundError(argv[0])
    return (str(resolved), *argv[1:])
