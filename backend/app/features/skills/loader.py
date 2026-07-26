from __future__ import annotations

import hashlib
from pathlib import Path

import yaml
from pydantic import ValidationError

from .models import SkillFrontmatter, SkillRecord, SkillSource


SKILL_FILE = "SKILL.md"
MAX_SKILL_BYTES = 64 * 1024
BUNDLED_SKILLS_ROOT = Path(__file__).resolve().parent / "bundled"
BUNDLED_SKILL_NAMES = frozenset({"skill-creator", "skill-installer"})


def _relative_skill_path(source: SkillSource, name: str) -> str:
    if source == "project":
        return f".claude/skills/{name}/{SKILL_FILE}"
    if source == "user":
        return f"skills/{name}/{SKILL_FILE}"
    return f"builtin/{name}/{SKILL_FILE}"


def _invalid_record(
    source: SkillSource,
    root: Path,
    name: str,
    error: str,
    *,
    sha256: str = "",
) -> SkillRecord:
    return SkillRecord(
        name=name,
        description="",
        version="",
        argument_hint="",
        when_to_use="",
        allowed_tools=(),
        paths=(),
        user_invocable=False,
        model_invocable=False,
        source=source,
        root=root,
        relative_path=_relative_skill_path(source, name),
        sha256=sha256,
        valid=False,
        errors=(error,),
    )


def _parse_frontmatter(text: str) -> tuple[SkillFrontmatter, str]:
    normalized = text.replace("\r\n", "\n")
    lines = normalized.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("SKILL.md 必须以 YAML frontmatter 开始")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("SKILL.md 缺少 frontmatter 结束标记") from exc
    try:
        raw = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise ValueError(f"YAML 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Skill frontmatter 必须是对象")
    try:
        frontmatter = SkillFrontmatter.model_validate(raw)
    except ValidationError as exc:
        messages = "; ".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()
        )
        raise ValueError(f"Skill frontmatter 无效：{messages}") from exc
    content = "\n".join(lines[end + 1 :]).strip()
    if not content:
        raise ValueError("Skill 正文不能为空")
    return frontmatter, content


def load_skill_directory(
    directory: Path,
    root: Path,
    source: SkillSource,
) -> SkillRecord:
    name = directory.name
    if directory.is_symlink():
        return _invalid_record(source, directory, name, "Skill 目录不能是符号链接")
    skill_file = directory / SKILL_FILE
    if not skill_file.exists():
        return _invalid_record(source, directory, name, "Skill 目录缺少 SKILL.md")
    if skill_file.is_symlink():
        return _invalid_record(source, directory, name, "SKILL.md 不能是符号链接")
    try:
        resolved = skill_file.resolve(strict=True)
        resolved_root = root.resolve(strict=True)
    except OSError as exc:
        return _invalid_record(source, directory, name, f"无法读取 Skill：{exc}")
    if resolved_root not in resolved.parents:
        return _invalid_record(source, directory, name, "Skill 路径逃逸")
    try:
        payload = skill_file.read_bytes()
    except OSError as exc:
        return _invalid_record(source, directory, name, f"无法读取 SKILL.md：{exc}")
    sha256 = hashlib.sha256(payload).hexdigest()
    if len(payload) > MAX_SKILL_BYTES:
        return _invalid_record(
            source, directory, name, "SKILL.md 不能超过 64 KB", sha256=sha256
        )
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return _invalid_record(
            source, directory, name, "SKILL.md 必须使用 UTF-8", sha256=sha256
        )
    try:
        frontmatter, content = _parse_frontmatter(text)
    except ValueError as exc:
        return _invalid_record(source, directory, name, str(exc), sha256=sha256)
    if frontmatter.name is not None and frontmatter.name != name:
        return _invalid_record(
            source,
            directory,
            name,
            "frontmatter name 必须与目录名一致",
            sha256=sha256,
        )
    return SkillRecord(
        name=name,
        description=frontmatter.description,
        version=frontmatter.version,
        argument_hint=frontmatter.argument_hint,
        when_to_use=frontmatter.when_to_use,
        allowed_tools=frontmatter.allowed_tools,
        paths=frontmatter.paths,
        user_invocable=frontmatter.user_invocable,
        model_invocable=not frontmatter.disable_model_invocation,
        source=source,
        root=directory,
        relative_path=_relative_skill_path(source, name),
        sha256=sha256,
        content=content,
    )


def load_skill_root(root: Path, source: SkillSource) -> dict[str, SkillRecord]:
    if not root.exists():
        return {}
    try:
        resolved_root = root.resolve(strict=True)
    except OSError:
        return {}
    records: dict[str, SkillRecord] = {}
    for directory in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if directory.is_dir() or directory.is_symlink():
            record = load_skill_directory(directory, resolved_root, source)
            records[record.name] = record
    return records


def load_bundled_skills() -> dict[str, SkillRecord]:
    records = load_skill_root(BUNDLED_SKILLS_ROOT, "system")
    if set(records) != BUNDLED_SKILL_NAMES:
        raise RuntimeError("内置 Skill 清单不完整")
    invalid = [record for record in records.values() if not record.valid]
    if invalid:
        details = "；".join(
            f"{record.name}: {'；'.join(record.errors)}" for record in invalid
        )
        raise RuntimeError(f"内置 Skill 格式无效：{details}")
    return records


def load_effective_skills(
    project_root: Path,
    user_root: Path,
) -> dict[str, SkillRecord]:
    user = load_skill_root(user_root, "user")
    project = load_skill_root(project_root / ".claude" / "skills", "project")
    bundled = load_bundled_skills()
    effective = dict(user)
    for name, record in project.items():
        shadowed = "user" if name in user else None
        effective[name] = record.with_shadowed(shadowed)
    for name, record in bundled.items():
        shadowed = effective[name].source if name in effective else None
        effective[name] = record.with_shadowed(shadowed)
    return effective
