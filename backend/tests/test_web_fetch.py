import pytest

from app.features.network.downloader import WebDownload
from app.features.network.runtime import RunNetworkSnapshot
from app.features.network.downloader import WebAccessError
from app.features.network.web_content import ParsedWebContent, parse_web_content
from app.features.tools.web_fetch import web_fetch_tool
from app.runtime.tools.artifacts import delete_run_artifacts, resolve_artifact
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.errors import ToolFailure


@pytest.mark.parametrize(
    ("mime_type", "content", "expected"),
    [
        ("text/markdown", b"# Report\n\nUseful markdown.", "Useful markdown."),
        ("text/plain", b"plain text body", "plain text body"),
        ("application/json", b'{"items":[1,2],"ok":true}', '"items": ['),
    ],
)
def test_structured_text_formats_are_preserved(mime_type, content, expected):
    parsed = parse_web_content(
        content,
        mime_type=mime_type,
        content_type=f"{mime_type}; charset=utf-8",
        fallback_title="example.com",
    )
    assert expected in parsed.text


def test_html_content_excludes_chrome_and_preserves_structured_article():
    parsed = parse_web_content(
        b"""
        <html><head><title>Agent Report</title></head><body>
          <header>Global header</header><nav>Navigation text</nav>
          <main><h1>Results</h1><p>Useful paragraph.</p>
            <pre>print("ok")</pre>
            <table><tr><th>Name</th><th>Value</th></tr><tr><td>A</td><td>1</td></tr></table>
          </main><footer>Global footer</footer>
        </body></html>
        """,
        mime_type="text/html",
        content_type="text/html; charset=utf-8",
        fallback_title="example.com",
    )
    assert parsed.title == "Agent Report"
    assert "Useful paragraph." in parsed.text
    assert 'print("ok")' in parsed.text
    assert "| Name | Value |" in parsed.text
    assert "Navigation text" not in parsed.text
    assert "Global footer" not in parsed.text


@pytest.mark.asyncio
async def test_web_fetch_persists_long_text_and_returns_bounded_excerpt(monkeypatch):
    run_id = "web-fetch-long"
    html = (
        "<html><head><title>Long Page</title></head><main><h1>Overview</h1>"
        + "".join(f"<p>Section {index} {'context ' * 100}</p>" for index in range(180))
        + "</main></html>"
    ).encode()

    async def download(*_args, **_kwargs):
        return WebDownload(
            content=html,
            final_url="https://example.com/report?utm_source=test&id=1",
            mime_type="text/html",
            status_code=200,
            content_type="text/html; charset=utf-8",
        )

    monkeypatch.setattr("app.features.tools.web_fetch.download_public_url", download)
    snapshot = RunNetworkSnapshot(enabled=True, fetch_enabled=True, policy_hash="a" * 64)
    spec = web_fetch_tool(snapshot)
    try:
        result = await spec.handler(
            ToolContext(run_id, "fetch-call"),
            spec.validate({"url": "https://example.com/report", "objective": "Section 120"}),
        )
        assert result.artifact_path.endswith(".json")
        assert result.artifact_media_type == "application/json"
        assert resolve_artifact(result.artifact_path).is_file()
        assert result.model_payload["final_url"] == "https://example.com/report?id=1"
        assert result.model_payload["content_truncated"] is True
        assert "Section 120" in result.model_payload["content"]
        assert result.citations[0]["source_type"] == "web"
    finally:
        delete_run_artifacts([run_id])


@pytest.mark.asyncio
async def test_web_fetch_saves_scanned_pdf_as_binary_artifact(monkeypatch):
    run_id = "web-fetch-pdf"

    async def download(*_args, **_kwargs):
        return WebDownload(
            content=b"%PDF-scanned",
            final_url="https://example.com/scan.pdf",
            mime_type="application/pdf",
            status_code=200,
            content_type="application/pdf",
        )

    monkeypatch.setattr("app.features.tools.web_fetch.download_public_url", download)
    monkeypatch.setattr(
        "app.features.tools.web_fetch.parse_web_content",
        lambda *_args, **_kwargs: ParsedWebContent(
            "scan.pdf",
            (),
            "",
            page_count=3,
            scanned_pdf=True,
        ),
    )
    spec = web_fetch_tool(
        RunNetworkSnapshot(enabled=True, fetch_enabled=True, policy_hash="a" * 64)
    )
    try:
        result = await spec.handler(
            ToolContext(run_id, "pdf-call"),
            spec.validate({"url": "https://example.com/scan.pdf"}),
        )
        assert result.artifact_path.endswith(".pdf")
        assert result.artifact_media_type == "application/pdf"
        assert resolve_artifact(result.artifact_path).read_bytes() == b"%PDF-scanned"
        assert result.data["scanned_pdf"] is True
        assert "导入知识库" in result.data["message"]
    finally:
        delete_run_artifacts([run_id])


@pytest.mark.asyncio
async def test_web_fetch_rejects_authenticated_url_before_network(monkeypatch):
    called = False

    async def download(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("must not send")

    monkeypatch.setattr("app.features.tools.web_fetch.download_public_url", download)
    spec = web_fetch_tool(
        RunNetworkSnapshot(enabled=True, fetch_enabled=True, policy_hash="a" * 64)
    )
    with pytest.raises(ToolFailure, match="认证参数"):
        await spec.handler(
            ToolContext("run", "call"),
            spec.validate({"url": "https://example.com/report?api_key=secret"}),
        )
    assert called is False


@pytest.mark.asyncio
async def test_web_fetch_classifies_private_address_as_wrong_transport(monkeypatch):
    async def download(*_args, **_kwargs):
        raise WebAccessError(422, "private_web_address", "禁止访问本机或内网地址")

    monkeypatch.setattr("app.features.tools.web_fetch.download_public_url", download)
    spec = web_fetch_tool(
        RunNetworkSnapshot(enabled=True, fetch_enabled=True, policy_hash="a" * 64)
    )

    with pytest.raises(ToolFailure) as failure:
        await spec.handler(
            ToolContext("run", "call"),
            spec.validate({"url": "http://localhost:8898/index.html"}),
        )

    assert failure.value.code == "WRONG_TRANSPORT"
    assert failure.value.retryable is False
    assert failure.value.details == {
        "web_code": "private_web_address",
        "status_code": 422,
        "expected_transport": "public_http",
        "recommended_tool": "shell",
    }
