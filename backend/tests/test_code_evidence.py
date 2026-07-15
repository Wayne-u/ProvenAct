from app.features.research.evidence import deduplicate_evidence
from app.features.research.tools import research_registry
from app.features.research.writer import _evidence_context, finalize_citations


def code_evidence(locator: str = "L4-L6") -> dict:
    return {
        "source_type": "code",
        "workspace_id": "workspace-1",
        "path": "src/service.py",
        "locator": locator,
        "excerpt": "return result",
        "content_hash": "abc123",
    }


def test_code_evidence_deduplication_uses_path_location_and_hash():
    evidence = code_evidence()
    result = deduplicate_evidence([evidence, dict(evidence), code_evidence("L8-L9")])
    assert len(result) == 2


def test_writer_renders_and_finalizes_code_citations_without_absolute_paths():
    evidence = [code_evidence()]
    context, included = _evidence_context(evidence, 1_000)
    report, citations = finalize_citations("结论 [1]", included)

    assert "code:src/service.py | L4-L6" in context
    assert report == "结论 [1]"
    assert citations[0]["path"] == "src/service.py"


def test_research_registry_adds_only_read_only_code_tools_when_enabled():
    default = research_registry()
    with_code = research_registry(include_code=True)

    assert default.names == {
        "search_knowledge_base",
        "list_documents",
        "search_document",
        "list_document_sections",
        "read_document_section",
        "submit_research_step",
    }
    assert with_code.names - default.names == {
        "inspect_repository",
        "search_code",
        "read_file",
        "git_diff",
    }
    assert all(with_code.get(name).effect == "read_only" for name in with_code.names)
