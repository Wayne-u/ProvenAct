import io
import tarfile

import pytest

from app.features.network.downloader import WebDownload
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
