import json

from app.features.models.providers import provider_adapter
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
