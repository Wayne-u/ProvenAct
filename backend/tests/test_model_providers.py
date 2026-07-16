import json

import pytest

from app.core.config import get_settings
from app.features.models.providers import provider_adapter
from app.ingestion.parsing import _html_blocks
from app.persistence.models import ModelProfile
from app.runtime.context import context_limits


def test_deepseek_adapter_uses_official_api_and_thinking_contract():
    adapter = provider_adapter("deepseek", "https://api.deepseek.com/v1")
    assert adapter.normalize_base_url("https://api.deepseek.com/v1") == "https://api.deepseek.com"
    assert adapter.thinking_options(False, "off") == {
        "extra_body": {"thinking": {"type": "disabled"}}
    }
    enabled = adapter.thinking_options(True, "xhigh")
    assert enabled["reasoning_effort"] == "max"
    assert enabled["extra_body"]["thinking"]["type"] == "enabled"
    assert adapter.rejects_tool_choice_with_thinking is True


def test_opencode_go_adapter_uses_go_openai_endpoint():
    adapter = provider_adapter("opencode_go", "https://example.com")
    assert adapter.normalize_base_url("https://example.com") == "https://opencode.ai/zen/go/v1"
    assert adapter.supports_tool_choice is False
    mimo_thinking = adapter.thinking_options_for_model("mimo-v2.5", True, "medium")
    assert mimo_thinking["reasoning_effort"] == "medium"
    assert mimo_thinking["extra_body"]["thinking"]["type"] == "enabled"
    deepseek_thinking = adapter.thinking_options_for_model(
        "deepseek-v4-flash", True, "xhigh"
    )
    assert deepseek_thinking["reasoning_effort"] == "max"
    assert deepseek_thinking["extra_body"]["thinking"]["type"] == "enabled"


def test_opencode_go_normalizes_deepseek_dsml_tool_calls():
    adapter = provider_adapter("opencode_go", "https://example.com")
    decision = adapter.normalize_tool_decision(
        {
            "role": "assistant",
            "content": (
                "<｜｜DSML｜｜tool_calls>\n"
                '<｜｜DSML｜｜invoke name="read_document_section">\n'
                '<｜｜DSML｜｜parameter name="document_id" string="true">'
                "doc-1</｜｜DSML｜｜parameter>\n"
                '<｜｜DSML｜｜parameter name="page" string="false">'
                "8</｜｜DSML｜｜parameter>\n"
                "</｜｜DSML｜｜invoke>\n"
                "</｜｜DSML｜｜tool_calls>"
            ),
        }
    )

    assert decision["content"] == ""
    assert len(decision["tool_calls"]) == 1
    call = decision["tool_calls"][0]
    assert call["function"]["name"] == "read_document_section"
    assert json.loads(call["function"]["arguments"]) == {
        "document_id": "doc-1",
        "page": 8,
    }


def test_opencode_go_normalizes_spaced_dsml_tool_calls():
    adapter = provider_adapter("opencode_go", "https://example.com")
    decision = adapter.normalize_tool_decision(
        {
            "content": (
                "< | | DSML | | tool_calls>"
                '< | | DSML | | invoke name="read_document_section">'
                '< | | DSML | | parameter name="page" string="false">39'
                "</ | | DSML | | parameter>"
                "</ | | DSML | | invoke>"
                "</ | | DSML | | tool_calls>"
            )
        }
    )

    assert decision["content"] == ""
    assert json.loads(decision["tool_calls"][0]["function"]["arguments"]) == {"page": 39}


def test_opencode_go_extracts_one_dsml_block_without_leaking_surrounding_text():
    adapter = provider_adapter("opencode_go", "https://example.com")
    decision = adapter.normalize_tool_decision(
        {
            "content": (
                "我先读取文件。\n"
                "<｜｜DSML｜｜tool_calls>"
                '<｜｜DSML｜｜invoke name = "read_file">'
                '<｜｜DSML｜｜parameter name="path" string="true">main.py'
                "</｜｜DSML｜｜parameter>"
                "</｜｜DSML｜｜invoke>"
                "</｜｜DSML｜｜tool_calls>"
            )
        }
    )

    assert decision["content"] == "我先读取文件。"
    assert json.loads(decision["tool_calls"][0]["function"]["arguments"]) == {
        "path": "main.py"
    }


def test_opencode_go_rejects_partially_parsed_dsml():
    adapter = provider_adapter("opencode_go", "https://example.com")

    with pytest.raises(ValueError, match="无效的 DSML 工具参数"):
        adapter.normalize_tool_decision(
            {
                "content": (
                    "<｜｜DSML｜｜tool_calls>"
                    '<｜｜DSML｜｜invoke name="read_file">unparsed'
                    "</｜｜DSML｜｜invoke>"
                    "</｜｜DSML｜｜tool_calls>"
                )
            }
        )


def _profile(context_window: int) -> ModelProfile:
    return ModelProfile(
        name="预算测试",
        kind="chat",
        provider="deepseek",
        base_url="https://api.example.test",
        model="test",
        context_window=context_window,
        max_output_tokens=16_000,
    )


def test_reference_model_budgets_match_intent_and_context():
    limits = context_limits(_profile(200_000), "comparison")
    assert limits.evidence_tokens == 48_000
    assert limits.history_tokens == 24_000
    assert limits.output_tokens == 8_000
    large_context_thinking = context_limits(_profile(128_000), "comparison", "high")
    assert (
        large_context_thinking.input_tokens
        + large_context_thinking.output_tokens
        + large_context_thinking.safety_tokens
        == 128_000
    )


def test_thinking_budget_is_shared_and_configurable(monkeypatch):
    monkeypatch.setenv(
        "RAG_CHAT_OUTPUT_BUDGETS",
        json.dumps(
            {
                "fact": 3000,
                "standard": 6000,
                "deep": 8000,
                "low": 4000,
                "medium": 6000,
                "high": 9000,
                "xhigh": 16000,
            }
        ),
    )
    get_settings.cache_clear()
    try:
        assert context_limits(_profile(200_000), "fact", "high").output_tokens == 9000
    finally:
        get_settings.cache_clear()


def test_modelscope_embedded_readme_is_extracted_from_dynamic_html():
    detail = {
        "Name": "Example Model",
        "Architectures": ["ExampleArchitecture"],
        "BaseModel": ["Base/Model"],
        "License": "apache-2.0",
        "ReadMeContent": "# 使用说明\n\n这是由动态页面内嵌的模型正文。",
    }
    encoded = json.dumps(json.dumps(detail, ensure_ascii=False), ensure_ascii=False)
    blocks = _html_blocks(f"<html><script>window.__detail_data__ = {encoded};</script></html>")
    assert any("动态页面内嵌" in block.text for block in blocks)
    assert any("ExampleArchitecture" in block.text for block in blocks)
