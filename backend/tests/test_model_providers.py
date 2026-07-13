import json

from app.features.models.providers import provider_adapter
from app.model_budget import agent_decision_budget, agent_final_budget, chat_budget
from app.parsing import _html_blocks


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


def test_reference_model_budgets_match_intent_and_context():
    assert chat_budget(200000, "fact").__dict__ == {
        "budget_type": "chat_fact",
        "evidence_tokens": 8000,
        "history_tokens": 4000,
        "output_tokens": 2500,
    }
    assert chat_budget(200000, "comparison").evidence_tokens == 32000
    assert chat_budget(12000, "comparison").evidence_tokens == 5500
    assert agent_decision_budget(200000).evidence_tokens + agent_decision_budget(
        200000
    ).history_tokens == 20000
    assert agent_final_budget(200000).evidence_tokens == 64000
    assert agent_final_budget(200000).history_tokens == 12000
    assert agent_final_budget(200000).output_tokens == 8000
    constrained = agent_final_budget(32000)
    assert (
        constrained.evidence_tokens
        + constrained.history_tokens
        + constrained.output_tokens
        + 1000
        <= 32000
    )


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
