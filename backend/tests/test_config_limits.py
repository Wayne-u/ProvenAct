import pytest
from pydantic import ValidationError

from app.core.config import CHAT_TOOL_HARD_LIMIT, Settings


def test_tool_budget_accepts_bounded_long_horizon_runs():
    settings = Settings()

    assert settings.chat_tool_max_calls == 1_024
    assert settings.chat_tool_max_rounds == 1_024


@pytest.mark.parametrize("field", ["chat_tool_max_calls", "chat_tool_max_rounds"])
def test_tool_budget_rejects_values_above_hard_limit(field):
    with pytest.raises(ValidationError):
        Settings(**{field: CHAT_TOOL_HARD_LIMIT + 1})
