import io
import tarfile

import pytest

from app.features.network.downloader import WebAccessError, WebDownload
from app.features.skills import github_source
from app.features.skills.github_source import (
    GitHubSkillSourceError,
    github_skill_directories,
    parse_github_skill_url,
)


def _archive(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(f"repo-main/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _archive_with_link(
    files: dict[str, bytes],
    link_name: str,
    link_target: str,
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        link = tarfile.TarInfo(f"repo-main/{link_name}")
        link.type = tarfile.SYMTYPE
        link.linkname = link_target
        archive.addfile(link)
        for name, content in files.items():
            info = tarfile.TarInfo(f"repo-main/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_github_skill_url_accepts_repository_and_tree_directory():
    repository = parse_github_skill_url("https://github.com/owner/repo")
    directory = parse_github_skill_url(
        "https://github.com/owner/repo/tree/main/skills/review"
    )

    assert repository.archive_url.endswith("/owner/repo/tar.gz/HEAD")
    assert directory.ref == "main"
    assert directory.path == ("skills", "review")

    with pytest.raises(GitHubSkillSourceError):
        parse_github_skill_url("https://example.com/owner/repo")


@pytest.mark.asyncio
async def test_github_repository_discovers_multiple_skills_without_workspace_copy(
    monkeypatch,
):
    content = _archive(
        {
            "skills/review/SKILL.md": (
                b"---\nname: review\ndescription: Review code\n---\n\n# Review\n"
            ),
            "skills/review/reference.md": b"details",
            "skills/docs/SKILL.md": (
                b"---\nname: docs\ndescription: Write docs\n---\n\n# Docs\n"
            ),
        }
    )

    async def download(url: str, **_kwargs):
        assert url == "https://codeload.github.com/owner/repo/tar.gz/HEAD"
        return WebDownload(
            content=content,
            final_url=url,
            mime_type="application/x-gzip",
            status_code=200,
            content_type="application/x-gzip",
        )

    monkeypatch.setattr(github_source, "download_public_url", download)
    async with github_skill_directories(
        "https://github.com/owner/repo",
        blocked_domains=(),
    ) as directories:
        assert [path.name for path in directories] == ["docs", "review"]
        assert (directories[1] / "reference.md").read_text() == "details"


@pytest.mark.asyncio
async def test_github_repository_root_skill_keeps_repository_name(monkeypatch):
    content = _archive(
        {
            "SKILL.md": (
                b"---\nname: repo\ndescription: Root workflow\n---\n\n# Root\n"
            ),
        }
    )

    async def download(url: str, **_kwargs):
        return WebDownload(
            content=content,
            final_url=url,
            mime_type="application/x-gzip",
            status_code=200,
            content_type="application/x-gzip",
        )

    monkeypatch.setattr(github_source, "download_public_url", download)
    async with github_skill_directories(
        "https://github.com/owner/repo",
        blocked_domains=(),
    ) as directories:
        assert [path.name for path in directories] == ["repo"]


@pytest.mark.asyncio
async def test_github_tree_ignores_links_outside_selected_skill(monkeypatch):
    content = _archive_with_link(
        {
            "skills/review/SKILL.md": (
                b"---\nname: review\ndescription: Review code\n---\n\n# Review\n"
            ),
        },
        "shared/latest",
        "../releases/current",
    )

    async def download(url: str, **_kwargs):
        return WebDownload(
            content=content,
            final_url=url,
            mime_type="application/x-gzip",
            status_code=200,
            content_type="application/x-gzip",
        )

    monkeypatch.setattr(github_source, "download_public_url", download)
    async with github_skill_directories(
        "https://github.com/owner/repo/tree/main/skills/review",
        blocked_domains=(),
    ) as directories:
        assert [path.name for path in directories] == ["review"]


@pytest.mark.asyncio
async def test_github_tree_rejects_link_inside_selected_skill(monkeypatch):
    content = _archive_with_link(
        {
            "skills/review/SKILL.md": (
                b"---\nname: review\ndescription: Review code\n---\n\n# Review\n"
            ),
        },
        "skills/review/reference.md",
        "../../shared/reference.md",
    )

    async def download(url: str, **_kwargs):
        return WebDownload(
            content=content,
            final_url=url,
            mime_type="application/x-gzip",
            status_code=200,
            content_type="application/x-gzip",
        )

    monkeypatch.setattr(github_source, "download_public_url", download)
    with pytest.raises(
        GitHubSkillSourceError,
        match=r"skills/review/reference\.md",
    ):
        async with github_skill_directories(
            "https://github.com/owner/repo/tree/main/skills/review",
            blocked_domains=(),
        ):
            pass


@pytest.mark.asyncio
async def test_github_download_retries_transient_network_errors(monkeypatch):
    content = _archive(
        {
            "skills/review/SKILL.md": (
                b"---\nname: review\ndescription: Review code\n---\n\n# Review\n"
            ),
        }
    )
    attempts = 0

    async def download(url: str, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 5:
            raise WebAccessError(502, "web_connection_failed", "网页连接失败")
        return WebDownload(
            content=content,
            final_url=url,
            mime_type="application/x-gzip",
            status_code=200,
            content_type="application/x-gzip",
        )

    async def no_sleep(_seconds: float):
        return None

    monkeypatch.setattr(github_source, "download_public_url", download)
    monkeypatch.setattr(github_source.asyncio, "sleep", no_sleep)
    async with github_skill_directories(
        "https://github.com/owner/repo/tree/main/skills/review",
        blocked_domains=(),
    ):
        pass
    assert attempts == 5


@pytest.mark.asyncio
async def test_github_download_does_not_retry_policy_errors(monkeypatch):
    attempts = 0

    async def download(_url: str, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise WebAccessError(403, "web_domain_blocked", "项目已禁止访问域名")

    monkeypatch.setattr(github_source, "download_public_url", download)
    with pytest.raises(WebAccessError, match="项目已禁止访问域名"):
        async with github_skill_directories(
            "https://github.com/owner/repo/tree/main/skills/review",
            blocked_domains=("github.com",),
        ):
            pass
    assert attempts == 1
