import pytest
from pydantic import ValidationError

from app.core.config import CHAT_TOOL_HARD_LIMIT, Settings


def test_tool_budget_accepts_bounded_long_horizon_runs():
    settings = Settings(
        chat_tool_max_calls=CHAT_TOOL_HARD_LIMIT,
        chat_tool_max_rounds=CHAT_TOOL_HARD_LIMIT,
    )

    assert settings.chat_tool_max_calls == 256
    assert settings.chat_tool_max_rounds == 256


@pytest.mark.parametrize("field", ["chat_tool_max_calls", "chat_tool_max_rounds"])
def test_tool_budget_rejects_values_above_hard_limit(field):
    with pytest.raises(ValidationError):
        Settings(**{field: CHAT_TOOL_HARD_LIMIT + 1})
