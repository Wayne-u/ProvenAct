from pathlib import Path

from app.features.research.evidence import deduplicate_evidence
from app.features.research.tools import research_registry
from app.features.research.writer import _evidence_context, finalize_citations
from app.features.tools.code_read import code_read_tools
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.runtime.workspace.paths import Workspace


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


def test_writer_preserves_numeric_literals_inside_markdown_code():
    evidence = [code_evidence()]

    report, citations = finalize_citations(
        "样例输入为 `[42]`，代码块为：\n```python\nvalues = [1, 2]\n```\n结论 [1]，无效引用 [42]。",
        evidence,
    )

    assert "`[42]`" in report
    assert "values = [1, 2]" in report
    assert "结论 [1]" in report
    assert "无效引用 。" in report
    assert len(citations) == 1


def test_research_registry_adds_only_read_only_code_tools_when_enabled(tmp_path: Path):
    knowledge_specs = tuple(
        knowledge_tools((KnowledgeScope("kb", "知识库", (), "profile"),))
    )
    default = research_registry(knowledge_specs)
    with_code = research_registry(
        (*knowledge_specs, *code_read_tools(Workspace.open(str(tmp_path))))
    )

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


def test_research_registry_can_be_code_only(tmp_path: Path):
    registry = research_registry(
        tuple(code_read_tools(Workspace.open(str(tmp_path))))
    )

    assert registry.names == {
        "inspect_repository",
        "search_code",
        "read_file",
        "git_diff",
        "submit_research_step",
    }
