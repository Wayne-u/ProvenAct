import pytest
from sqlalchemy import inspect

from app.persistence.database import engine, init_database
from app.persistence.migrations.runner import migrate_database
from app.persistence.models import ModelProfile
from app.runtime.context import (
    context_limits,
    pack_history,
    serialized_tokens,
)
from app.runtime.tools.context import ToolContextBuffer, ToolContextExhausted


def profile(context_window: int, max_output_tokens: int) -> ModelProfile:
    return ModelProfile(
        name="test",
        kind="chat",
        provider="openai",
        base_url="https://example.test/v1",
        model="test-model",
        context_window=context_window,
        max_output_tokens=max_output_tokens,
    )


def test_conversation_run_schema_is_created():
    init_database()
    names = set(inspect(engine).get_table_names())
    assert {
        "conversation_runs",
        "tool_executions",
        "tool_approvals",
        "conversation_permission_grants",
        "run_events",
        "knowledge_base_cleanups",
    } <= names
    assert not {"agent_tasks", "agent_research_subtasks", "agent_tool_executions"} & names
    knowledge_columns = {item["name"] for item in inspect(engine).get_columns("knowledge_bases")}
    assert "planner_profile_id" not in knowledge_columns
    assert "local_fallback_profile_id" not in knowledge_columns
    embedding_column = next(
        item
        for item in inspect(engine).get_columns("knowledge_bases")
        if item["name"] == "embedding_profile_id"
    )
    assert embedding_column["nullable"] is True
    run_columns = {item["name"] for item in inspect(engine).get_columns("conversation_runs")}
    assert {
        "scope_json",
        "workspace_root",
        "tool_checkpoint_json",
        "retry_of_run_id",
        "shell_policy_json",
        "shell_policy_hash",
    } <= run_columns
    assert "code_tools_enabled" not in run_columns
    execution_columns = {
        item["name"] for item in inspect(engine).get_columns("tool_executions")
    }
    assert {"effect", "side_effect_started"} <= execution_columns
    assert "research_steps" not in names


def test_migration_drops_multiple_obsolete_columns_in_one_transaction():
    init_database()
    with engine.begin() as connection:
        assert connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations "
            "WHERE version = '20260716_project_scoped_chat_v1'"
        ).first()
        message_columns = {
            item["name"] for item in inspect(connection).get_columns("messages")
        }
        for column in ("failure_stage", "locally_retryable"):
            if column not in message_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE messages ADD COLUMN {column} VARCHAR(24)"
                )

    migrate_database()

    message_columns = {item["name"] for item in inspect(engine).get_columns("messages")}
    assert "failure_stage" not in message_columns
    assert "locally_retryable" not in message_columns


def test_context_limits_use_the_same_workflow_for_large_context_profiles():
    limits_128k = context_limits(profile(128_000, 16_000), "comparison", "high", 1_000)
    limits_200k = context_limits(profile(200_000, 16_000), "comparison", "high", 2_000)

    assert limits_128k.output_tokens == limits_200k.output_tokens == 16_000
    assert limits_128k.evidence_tokens == limits_200k.evidence_tokens == 48_000
    assert limits_128k.history_tokens == limits_200k.history_tokens == 24_000
    assert limits_128k.tool_tokens == limits_200k.tool_tokens == 32_000
    assert limits_128k.tool_min_tokens == limits_200k.tool_min_tokens == 2_000
    assert limits_128k.tool_hard_tokens == limits_200k.tool_hard_tokens == 48_000
    assert context_limits(profile(128_000, 16_000), "deep").output_tokens == 8_000
    no_rag = context_limits(
        profile(128_000, 16_000),
        "comparison",
        "high",
        tools_enabled=False,
    )
    assert no_rag.tool_tokens == 0
    assert no_rag.tool_min_tokens == 0
    assert no_rag.tool_hard_tokens == 0
    assert no_rag.evidence_tokens == 0


def test_history_packing_keeps_complete_turns():
    messages = [
        {"role": "user", "content": "one", "status": "succeeded"},
        {"role": "assistant", "content": "answer one", "status": "succeeded"},
        {"role": "user", "content": "two", "status": "succeeded"},
        {"role": "assistant", "content": "answer two", "status": "succeeded"},
    ]
    packed = pack_history(messages, 100)

    assert [item["role"] for item in packed.messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_history_packing_drops_a_turn_instead_of_truncating_it():
    messages = [
        {"role": "user", "content": "旧问题", "status": "succeeded"},
        {"role": "assistant", "content": "旧回答", "status": "succeeded"},
        {"role": "user", "content": "新问题" * 500, "status": "succeeded"},
        {"role": "assistant", "content": "新回答" * 500, "status": "succeeded"},
    ]

    packed = pack_history(messages, 300)

    assert packed.messages == []
    assert packed.dropped_groups == 2


def test_history_packing_ignores_incomplete_and_failed_turns():
    messages = [
        {"role": "user", "content": "kept", "status": "succeeded"},
        {"role": "assistant", "content": "answer", "status": "succeeded"},
        {"role": "user", "content": "failed", "status": "succeeded"},
        {"role": "assistant", "content": "error", "status": "failed"},
        {"role": "user", "content": "pending", "status": "succeeded"},
    ]

    packed = pack_history(messages, 1_000)

    assert [item["content"] for item in packed.messages] == ["kept", "answer"]


def _tool_group(call_id: str, content: str):
    return (
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": call_id, "function": {"name": "read", "arguments": "{}"}}
            ],
        },
        [{"role": "tool", "tool_call_id": call_id, "content": content}],
    )


def test_tool_context_rejects_incomplete_multi_call_group():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=1_000,
        max_tool_tokens=1_000,
    )
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "call-1", "function": {"name": "read", "arguments": "{}"}},
            {"id": "call-2", "function": {"name": "read", "arguments": "{}"}},
        ],
    }

    with pytest.raises(ValueError, match="缺少对应结果"):
        buffer.add_group(
            assistant,
            [{"role": "tool", "tool_call_id": "call-1", "content": "partial"}],
            context_keys=set(),
            kind="text",
        )


def test_tool_context_accepts_complete_historical_tool_groups_and_handoff():
    assistant, results = _tool_group("history-call", "history-result")
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "previous"},
        assistant,
        *results,
        {"role": "system", "content": "session-memory"},
        {"role": "assistant", "content": "previous answer"},
        {"role": "user", "content": "current"},
    ]

    buffer = ToolContextBuffer(
        messages,
        max_context_tokens=100_000,
        max_tool_tokens=10_000,
    )

    assert buffer.messages == messages


def test_tool_context_never_silently_reclaims_history():
    messages = [{"role": "system", "content": "system"}]
    for index in range(4):
        messages.extend(
            [
                {"role": "user", "content": f"question-{index}"},
                {"role": "assistant", "content": f"answer-{index}"},
            ]
        )
    messages.append({"role": "user", "content": "current"})
    buffer = ToolContextBuffer(
        messages,
        max_context_tokens=100_000,
        max_tool_tokens=10_000,
    )
    assistant, results = _tool_group("call-1", "result" * 200)
    buffer.max_context_tokens = serialized_tokens([*messages, assistant, *results]) - 1

    buffer.add_group(assistant, results, context_keys=set(), kind="text")

    with pytest.raises(ToolContextExhausted, match="tool_context_exhausted"):
        buffer.ensure_within_limits()
    assert len(buffer.history) == 4
    assert len(buffer.groups) == 1


def test_tool_context_never_silently_drops_complete_groups():
    content = "same-size-result" * 20
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=100_000,
        max_tool_tokens=1,
    )
    first = _tool_group("call-1", content)
    second = _tool_group("call-2", content)

    buffer.add_group(*first, context_keys={"document:one"}, kind="text")
    buffer.add_group(*second, context_keys={"document:one"}, kind="text")

    with pytest.raises(ToolContextExhausted, match="tool_context_exhausted"):
        buffer.ensure_within_limits()
    assert [
        group.messages[0]["tool_calls"][0]["id"] for group in buffer.groups
    ] == ["call-1", "call-2"]


def test_tool_context_tokens_include_assistant_arguments_and_results():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=100_000,
        max_tool_tokens=100_000,
    )
    assistant, results = _tool_group("call-1", "result")
    assistant["tool_calls"][0]["function"]["arguments"] = "x" * 2_000
    buffer.add_group(assistant, results, context_keys=set(), kind="text")

    assert buffer.tool_tokens == serialized_tokens([assistant, *results])
