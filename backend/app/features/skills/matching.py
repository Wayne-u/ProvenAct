from __future__ import annotations

import re
from functools import lru_cache

from .runtime import SkillCatalogSnapshot, SkillSnapshot


_QUOTED_PATH = re.compile(r"`([^`\r\n]+)`|\"([^\"\r\n]+)\"|'([^'\r\n]+)'")
_PATH_TOKEN = re.compile(
    r"(?<![\w])(?:[A-Za-z]:[\\/])?[^\s\"'`<>|]+(?:[\\/][^\s\"'`<>|]+)*"
    r"\.[A-Za-z0-9]{1,16}(?![\w])"
)
_TRAILING_PUNCTUATION = ".,;:!?，。；：！？)]}）】》"


def _normalize_path(value: str) -> str:
    path = value.strip().strip(_TRAILING_PUNCTUATION).replace("\\", "/")
    if len(path) >= 2 and path[0].isalpha() and path[1] == ":":
        path = path[2:]
    return path.lstrip("/")


def _looks_like_path(value: str) -> bool:
    normalized = _normalize_path(value)
    leaf = normalized.rsplit("/", 1)[-1]
    return bool(normalized and ("/" in normalized or "." in leaf.strip(".")))


def referenced_paths(content: str, explicit_paths: tuple[str, ...] = ()) -> tuple[str, ...]:
    candidates = [_normalize_path(path) for path in explicit_paths]
    for match in _QUOTED_PATH.finditer(content):
        value = next(group for group in match.groups() if group is not None)
        if _looks_like_path(value):
            candidates.append(_normalize_path(value))
    candidates.extend(_normalize_path(match.group(0)) for match in _PATH_TOKEN.finditer(content))
    return tuple(dict.fromkeys(path for path in candidates if path))


@lru_cache(maxsize=512)
def _pattern_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.startswith("/")
    pattern = pattern.lstrip("/")
    directory_tree = pattern.endswith("/**")
    if directory_tree:
        pattern = pattern[:-3]
    index = 0
    pieces: list[str] = []
    while index < len(pattern):
        character = pattern[index]
        if character == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    pieces.append("(?:.*/)?")
                    index += 1
                else:
                    pieces.append(".*")
                continue
            pieces.append("[^/]*")
        elif character == "?":
            pieces.append("[^/]")
        else:
            pieces.append(re.escape(character))
        index += 1
    prefix = "^" if anchored or "/" in pattern else r"^(?:.*/)?"
    suffix = r"(?:/.*)?$" if directory_tree else "$"
    return re.compile(prefix + "".join(pieces) + suffix, re.IGNORECASE)


def path_matches(patterns: tuple[str, ...], path: str) -> bool:
    normalized = _normalize_path(path)
    matched = False
    for raw_pattern in patterns:
        excluded = raw_pattern.startswith("!")
        pattern = raw_pattern[1:] if excluded else raw_pattern
        if _pattern_regex(pattern).fullmatch(normalized):
            matched = not excluded
    return matched


def matching_path_skills(
    catalog: SkillCatalogSnapshot,
    paths: tuple[str, ...],
) -> tuple[SkillSnapshot, ...]:
    return tuple(
        skill
        for skill in catalog.skills
        if skill.model_invocable
        and skill.paths
        and any(path_matches(skill.paths, path) for path in paths)
    )


def unique_path_skill(
    catalog: SkillCatalogSnapshot,
    content: str,
    explicit_paths: tuple[str, ...] = (),
) -> SkillSnapshot | None:
    matches = matching_path_skills(
        catalog,
        referenced_paths(content, explicit_paths),
    )
    return matches[0] if len(matches) == 1 else None
