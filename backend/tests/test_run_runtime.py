from sqlalchemy import inspect

from app.persistence.database import engine, init_database, migrate_database
from app.persistence.models import ModelProfile
from app.runtime.context import context_limits, pack_history, pack_tool_history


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
    assert {"conversation_runs", "research_steps", "tool_executions", "run_events"} <= names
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


def test_migration_drops_multiple_obsolete_columns_in_one_transaction():
    init_database()
    with engine.begin() as connection:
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

    assert limits_128k.output_tokens == limits_200k.output_tokens == 10_000
    assert limits_128k.evidence_tokens == limits_200k.evidence_tokens == 48_000
    assert limits_128k.history_tokens == limits_200k.history_tokens == 24_000
    assert limits_128k.tool_tokens == limits_200k.tool_tokens == 32_000
    assert limits_128k.tool_min_tokens == limits_200k.tool_min_tokens == 2_000
    assert limits_128k.tool_hard_tokens == limits_200k.tool_hard_tokens == 48_000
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


def test_tool_history_never_splits_call_and_result():
    group = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call-1", "type": "function", "function": {"name": "search"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "result"},
    ]
    packed = pack_tool_history(group, 1_000)
    assert packed.messages == group
    assert pack_tool_history(group, 1).messages == []


def test_tool_history_drops_incomplete_multi_call_group():
    group = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call-1", "type": "function", "function": {"name": "search"}},
                {"id": "call-2", "type": "function", "function": {"name": "search"}},
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "partial"},
    ]

    assert pack_tool_history(group, 1_000).messages == []
