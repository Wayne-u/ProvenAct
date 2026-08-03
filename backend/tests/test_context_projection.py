import json
from types import SimpleNamespace

from app.features.chat.runs.context_projection import (
    compact_retry_dialogue,
    is_context_length_error,
)


def test_compaction_retry_projects_arguments_without_dropping_tool_groups():
    dialogue = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {
                        "name": "shell",
                        "arguments": json.dumps({"command": "x" * 10_000}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "done"},
    ]

    projected = compact_retry_dialogue(dialogue)

    assert len(projected) == len(dialogue)
    assert projected[1] == dialogue[1]
    arguments = json.loads(projected[0]["tool_calls"][0]["function"]["arguments"])
    assert arguments["context_projection"] == "arguments_omitted"
    assert len(arguments["sha256"]) == 64
    assert dialogue[0]["tool_calls"][0]["function"]["arguments"] != arguments


def test_context_length_retry_only_accepts_provider_size_errors():
    size_error = RuntimeError("maximum context length exceeded")
    size_error.status_code = 400
    other_error = RuntimeError("authentication failed")
    other_error.status_code = 400

    assert is_context_length_error(size_error)
    assert not is_context_length_error(other_error)
    assert not is_context_length_error(SimpleNamespace(status_code=500, body={}))
