from app.chat import validate_citation_markers


def test_invalid_citation_markers_are_removed():
    answer = validate_citation_markers("事实一 [1]，未知来源 [9]。", 2)
    assert "[1]" in answer
    assert "[9]" not in answer

