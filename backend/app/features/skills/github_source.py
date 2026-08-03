from __future__ import annotations

import asyncio
import io
import re
import tarfile
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from app.features.network.downloader import WebAccessError, download_public_url


GITHUB_ARCHIVE_BYTES = 128 * 1024 * 1024
GITHUB_EXTRACTED_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_FILES = 4_096
MAX_DISCOVERED_SKILLS = 64
GITHUB_DOWNLOAD_ATTEMPTS = 5
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
_ARCHIVE_MIME_TYPES = frozenset(
    {"application/gzip", "application/x-gzip", "application/octet-stream"}
)
_TRANSIENT_WEB_ERRORS = frozenset(
    {"web_connection_failed", "web_dns_failed", "web_timeout"}
)


class GitHubSkillSourceError(ValueError):
    pass


@dataclass(frozen=True)
class GitHubSkillSource:
    owner: str
    repository: str
    ref: str
    path: tuple[str, ...]

    @property
    def archive_url(self) -> str:
        return (
            f"https://codeload.github.com/{quote(self.owner)}/"
            f"{quote(self.repository)}/tar.gz/{quote(self.ref)}"
        )


def parse_github_skill_url(url: str) -> GitHubSkillSource:
    parsed = urlsplit(url.strip())
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise GitHubSkillSourceError("只支持不含认证信息的 HTTPS GitHub 仓库或目录 URL")
    parts = tuple(unquote(part) for part in parsed.path.strip("/").split("/") if part)
    if len(parts) < 2:
        raise GitHubSkillSourceError("GitHub URL 必须包含仓库所有者和名称")
    owner, repository = parts[:2]
    repository = repository.removesuffix(".git")
    if not all(_SAFE_SEGMENT.fullmatch(item) for item in (owner, repository)):
        raise GitHubSkillSourceError("GitHub 仓库名称无效")
    if len(parts) == 2:
        return GitHubSkillSource(owner, repository, "HEAD", ())
    if len(parts) < 4 or parts[2] != "tree":
        raise GitHubSkillSourceError("GitHub URL 必须指向仓库或 tree 目录")
    ref = parts[3]
    path = parts[4:]
    if not _SAFE_SEGMENT.fullmatch(ref):
        raise GitHubSkillSourceError("GitHub ref 只能使用分支、标签或提交名称")
    if any(
        item in {"", ".", ".."} or "/" in item or "\\" in item
        for item in path
    ):
        raise GitHubSkillSourceError("GitHub Skill 路径无效")
    return GitHubSkillSource(owner, repository, ref, path)


def _selected_member(
    relative_parts: tuple[str, ...],
    selected_path: tuple[str, ...],
) -> bool:
    if not selected_path:
        return True
    return (
        relative_parts[: len(selected_path)] == selected_path
        or selected_path[: len(relative_parts)] == relative_parts
    )


def _extract_archive(
    content: bytes,
    destination: Path,
    selected_path: tuple[str, ...] = (),
) -> Path:
    extracted_bytes = 0
    extracted_files = 0
    archive_root = ""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(content), mode="r:gz")
    except tarfile.TarError as exc:
        raise GitHubSkillSourceError("GitHub 返回的仓库归档无效") from exc
    with archive:
        for member in archive:
            parts = PurePosixPath(member.name).parts
            if not parts or member.name.startswith("/") or ".." in parts:
                raise GitHubSkillSourceError("GitHub 仓库归档包含不安全路径")
            if not archive_root:
                archive_root = parts[0]
            if parts[0] != archive_root:
                raise GitHubSkillSourceError("GitHub 仓库归档包含多个根目录")
            relative_parts = parts[1:]
            if not relative_parts:
                continue
            if any(
                part in {"", ".", ".."} or "\\" in part or ":" in part
                for part in relative_parts
            ):
                raise GitHubSkillSourceError("GitHub 仓库归档包含不安全路径")
            if not _selected_member(relative_parts, selected_path):
                continue
            if member.issym() or member.islnk() or member.isdev():
                relative = PurePosixPath(*relative_parts).as_posix()
                raise GitHubSkillSourceError(
                    f"GitHub Skill 不能包含链接或设备文件：{relative}"
                )
            target = destination.joinpath(*relative_parts)
            if destination.resolve() not in target.resolve().parents:
                raise GitHubSkillSourceError("GitHub 仓库归档路径越界")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            extracted_files += 1
            extracted_bytes += member.size
            if extracted_files > MAX_ARCHIVE_FILES:
                raise GitHubSkillSourceError("GitHub 仓库文件过多")
            if extracted_bytes > GITHUB_EXTRACTED_BYTES:
                raise GitHubSkillSourceError("GitHub 仓库解压后过大")
            source = archive.extractfile(member)
            if source is None:
                raise GitHubSkillSourceError("GitHub 仓库文件读取失败")
            target.parent.mkdir(parents=True, exist_ok=True)
            with source, target.open("wb") as output:
                output.write(source.read())
    return destination


async def _download_archive(
    url: str,
    *,
    blocked_domains: tuple[str, ...],
):
    for attempt in range(GITHUB_DOWNLOAD_ATTEMPTS):
        try:
            return await download_public_url(
                url,
                blocked_domains=blocked_domains,
                accepted_mime_types=_ARCHIVE_MIME_TYPES,
                max_bytes=GITHUB_ARCHIVE_BYTES,
            )
        except WebAccessError as exc:
            if (
                exc.code not in _TRANSIENT_WEB_ERRORS
                or attempt == GITHUB_DOWNLOAD_ATTEMPTS - 1
            ):
                raise
            await asyncio.sleep(0.25 * (2**attempt))
    raise RuntimeError("GitHub Skill 下载重试状态无效")


def discover_skill_directories(root: Path) -> tuple[Path, ...]:
    if not root.is_dir():
        raise GitHubSkillSourceError("GitHub URL 指向的目录不存在")
    if (root / "SKILL.md").is_file():
        return (root,)
    candidates = sorted(
        {path.parent for path in root.rglob("SKILL.md")},
        key=lambda path: path.as_posix().casefold(),
    )
    roots = tuple(
        candidate
        for candidate in candidates
        if not any(parent in candidates for parent in candidate.parents)
    )
    if not roots:
        raise GitHubSkillSourceError("GitHub 目录中没有找到 SKILL.md")
    if len(roots) > MAX_DISCOVERED_SKILLS:
        raise GitHubSkillSourceError(
            f"一次最多安装 {MAX_DISCOVERED_SKILLS} 个 Skill"
        )
    return roots


@asynccontextmanager
async def github_skill_directories(
    url: str,
    *,
    blocked_domains: tuple[str, ...],
):
    source = parse_github_skill_url(url)
    download = await _download_archive(
        source.archive_url,
        blocked_domains=blocked_domains,
    )
    with tempfile.TemporaryDirectory(prefix="localrag-skill-") as temporary:
        root = _extract_archive(
            download.content,
            Path(temporary) / source.repository,
            source.path,
        )
        selected = root.joinpath(*source.path)
        yield discover_skill_directories(selected)
