import pytest
from pydantic import ValidationError

from app.core.config import AGENT_TOOL_HARD_LIMIT, Settings, get_settings


def test_tool_budget_accepts_bounded_long_horizon_runs():
    settings = Settings()

    assert settings.agent_tool_max_calls == 1_024
    assert settings.agent_tool_max_rounds == 1_024


@pytest.mark.parametrize("field", ["agent_tool_max_calls", "agent_tool_max_rounds"])
def test_tool_budget_rejects_values_above_hard_limit(field):
    with pytest.raises(ValidationError):
        Settings(**{field: AGENT_TOOL_HARD_LIMIT + 1})


def test_domain_environment_names_bind_without_a_global_prefix(monkeypatch):
    monkeypatch.setenv("AGENT_RUN_PARALLELISM", "7")
    monkeypatch.setenv("LOCAL_CHAT_MODEL", "local-model")
    monkeypatch.setenv("RAG_EMBEDDING_MODEL", "embedding-model")

    settings = Settings(_env_file=None)

    assert settings.agent_run_parallelism == 7
    assert settings.local_chat_model == "local-model"
    assert settings.rag_embedding_model == "embedding-model"


def test_deprecated_global_rag_name_fails_with_the_exact_replacement(monkeypatch):
    monkeypatch.setenv("RAG_CHAT_MODEL", "obsolete")
    get_settings.cache_clear()

    with pytest.raises(
        RuntimeError,
        match="RAG_CHAT_MODEL -> LOCAL_CHAT_MODEL",
    ):
        get_settings()

    get_settings.cache_clear()


def test_detached_shell_capacity_reserves_a_foreground_process_slot():
    with pytest.raises(
        ValidationError,
        match="SHELL_DETACHED_PARALLELISM",
    ):
        Settings(
            _env_file=None,
            shell_process_parallelism=4,
            shell_detached_parallelism=4,
        )
