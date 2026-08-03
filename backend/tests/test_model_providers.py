import json

import pytest

from app.features.models.providers import provider_adapter
from app.ingestion.parsing import _html_blocks
from app.persistence.migrations import runner as migrations
from app.persistence.models import ModelProfile
from app.runtime.context import context_limits


def test_deepseek_adapter_uses_official_api_and_thinking_contract():
    adapter = provider_adapter("deepseek")
    assert adapter.normalize_base_url("https://api.deepseek.com/v1") == "https://api.deepseek.com"
    assert adapter.thinking_options(False, "off") == {
        "extra_body": {"thinking": {"type": "disabled"}}
    }
    enabled = adapter.thinking_options(True, "xhigh")
    assert enabled["reasoning_effort"] == "max"
    assert enabled["extra_body"]["thinking"]["type"] == "enabled"
    assert adapter.thinking_options(True, "max")["reasoning_effort"] == "max"
    assert adapter.rejects_tool_choice_with_thinking is True


def test_provider_selection_is_explicit():
    assert provider_adapter("ollama").is_local is True
    assert provider_adapter("openai_compatible").is_local is False
    with pytest.raises(ValueError, match="不支持的模型供应商"):
        provider_adapter("unknown")


def test_opencode_go_adapter_uses_go_openai_endpoint():
    adapter = provider_adapter("opencode_go")
    assert adapter.normalize_base_url("https://example.com") == "https://opencode.ai/zen/go/v1"
    assert adapter.supports_tool_choice is True
    assert adapter.rejects_tool_choice_with_thinking is True
    mimo_thinking = adapter.thinking_options_for_model("mimo-v2.5", True, "xhigh")
    assert mimo_thinking["reasoning_effort"] == "high"
    assert mimo_thinking["extra_body"]["thinking"]["type"] == "enabled"
    deepseek_thinking = adapter.thinking_options_for_model(
        "deepseek-v4-flash", True, "xhigh"
    )
    assert deepseek_thinking["reasoning_effort"] == "xhigh"
    assert deepseek_thinking["extra_body"]["thinking"]["type"] == "enabled"
    assert (
        adapter.thinking_options_for_model("mimo-v2.5", True, "max")[
            "reasoning_effort"
        ]
        == "high"
    )
    assert (
        adapter.thinking_options_for_model("deepseek-v4-flash", True, "max")[
            "reasoning_effort"
        ]
        == "max"
    )


def test_opencode_go_stream_projection_never_exposes_partial_dsml():
    adapter = provider_adapter("opencode_go")

    assert adapter.visible_stream_text("我先读取文件。\n<｜") == "我先读取文件。"
    assert (
        adapter.visible_stream_text(
            "我先读取文件。\n<｜｜DSML｜｜tool_calls><｜｜DSML｜｜invoke"
        )
        == "我先读取文件。"
    )
    assert adapter.visible_stream_text("普通回答包含 a < b，不是工具协议。") == (
        "普通回答包含 a < b，不是工具协议。"
    )


def test_global_output_migration_normalizes_every_chat_profile(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    with test_db.session_factory() as session:
        legacy = ModelProfile(
            name="Legacy DeepSeek",
            kind="chat",
            provider="opencode_go",
            base_url="https://opencode.ai/zen/go/v1",
            model="deepseek-v4-flash",
            context_window=200_000,
            max_output_tokens=16_000,
        )
        previous_large_default = ModelProfile(
            name="Previous DeepSeek Default",
            kind="chat",
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-v4-pro",
            context_window=200_000,
            max_output_tokens=64_000,
        )
        other_model = ModelProfile(
            name="MiMo",
            kind="chat",
            provider="opencode_go",
            base_url="https://opencode.ai/zen/go/v1",
            model="mimo-v2.5",
            context_window=200_000,
            max_output_tokens=16_000,
        )
        customized = ModelProfile(
            name="Customized",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="custom-model",
            context_window=200_000,
            max_output_tokens=9_000,
        )
        session.add_all([legacy, previous_large_default, other_model, customized])
        session.commit()
        ids = legacy.id, previous_large_default.id, other_model.id, customized.id

    migrations.migrate_database()

    with test_db.session_factory() as session:
        assert session.get(ModelProfile, ids[0]).max_output_tokens == 32_000
        assert session.get(ModelProfile, ids[1]).max_output_tokens == 32_000
        assert session.get(ModelProfile, ids[2]).max_output_tokens == 32_000
        assert session.get(ModelProfile, ids[3]).max_output_tokens == 32_000


def test_opencode_go_normalizes_deepseek_dsml_tool_calls():
    adapter = provider_adapter("opencode_go")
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
    adapter = provider_adapter("opencode_go")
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
    adapter = provider_adapter("opencode_go")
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
    adapter = provider_adapter("opencode_go")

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
    assert limits.evidence_tokens == 64_000
    assert limits.output_tokens == 32_000
    large_context = context_limits(_profile(128_000), "comparison")
    assert (
        large_context.input_tokens
        + large_context.output_tokens
        + large_context.safety_tokens
        == 128_000
    )


def test_output_budget_ignores_the_model_profile_limit():
    profile = _profile(200_000)
    profile.max_output_tokens = 9_000

    assert context_limits(profile, "fact").output_tokens == 32_000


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
