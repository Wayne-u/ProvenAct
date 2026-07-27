import json

import pytest

from app.features.chat.runs.goal_guard import GoalProgressGuard
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.policy import AllowAllCallGuard
from app.runtime.tools.state import ToolLoopState


class ReviewModel:
    def __init__(self, action: str = "deny", *, malformed: bool = False) -> None:
        self.action = action
        self.malformed = malformed
        self.calls: list[tuple[list[dict[str, str]], dict]] = []

    async def tool_decision_with_usage(self, messages, tools, **kwargs):
        self.calls.append((messages, kwargs))
        calls = (
            []
            if self.malformed
            else [
                {
                    "function": {
                        "name": "commit_guard_decision",
                        "arguments": json.dumps(
                            {
                                "action": self.action,
                                "reason": (
                                    "与用户目标无关"
                                    if self.action == "deny"
                                    else "直接推进目标"
                                ),
                            },
                            ensure_ascii=False,
                        ),
                    }
                }
            ]
        )
        return {
            "content": "",
            "tool_calls": calls,
        }, {"input_tokens": 8, "output_tokens": 4}


def _guard(model: ReviewModel):
    state = ToolLoopState(
        [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "修复登录接口的超时问题"},
        ],
        prefix_hash="prefix",
    )
    return state, GoalProgressGuard(state, model, AllowAllCallGuard())


@pytest.mark.asyncio
async def test_concrete_first_call_skips_semantic_review():
    model = ReviewModel()
    _state, guard = _guard(model)

    decision = await guard.evaluate(
        ToolContext("run"),
        "search_code",
        {"query": "login timeout"},
        "concrete",
        1,
    )

    assert decision.action == "allow"
    assert model.calls == []


@pytest.mark.asyncio
async def test_placeholder_web_query_is_reviewed_without_thinking():
    model = ReviewModel("deny")
    state, guard = _guard(model)

    decision = await guard.evaluate(
        ToolContext("run"),
        "web_search",
        {"query": "test"},
        "placeholder",
        1,
    )

    assert decision.action == "deny"
    assert decision.failure_code == "OFF_GOAL_ACTION"
    assert state.model_calls == 1
    assert state.call_usages[0]["purpose"] == "tool_guard"
    messages, kwargs = model.calls[0]
    assert json.loads(messages[1]["content"])["user_goal"] == "修复登录接口的超时问题"
    assert kwargs["thinking_effort"] == "off"
    assert kwargs["tool_choice"] == "required"


@pytest.mark.asyncio
async def test_repeated_call_review_is_cached_in_loop_state():
    model = ReviewModel("deny")
    state, guard = _guard(model)
    state.groups.append(
        {
            "results": [
                {
                    "role": "tool",
                    "content": '{"error":{"code":"TIMEOUT","retryable":true}}',
                }
            ]
        }
    )

    first = await guard.evaluate(
        ToolContext("run"),
        "read_file",
        {"path": "backend/app.py"},
        "repeat",
        2,
    )
    second = await guard.evaluate(
        ToolContext("run"),
        "read_file",
        {"path": "backend/app.py"},
        "repeat",
        2,
    )

    assert first.failure_code == "NO_PROGRESS"
    assert second.failure_code == "NO_PROGRESS"
    assert len(model.calls) == 1
    assert state.guard_reviews["repeat"]["action"] == "deny"
    payload = json.loads(model.calls[0][0][1]["content"])
    assert '"code":"TIMEOUT"' in payload["recent_tool_results"][0]


@pytest.mark.asyncio
async def test_invalid_guard_output_fails_closed_with_typed_error():
    model = ReviewModel(malformed=True)
    _state, guard = _guard(model)

    decision = await guard.evaluate(
        ToolContext("run"),
        "web_fetch",
        {"url": "https://example.com"},
        "example-url",
        1,
    )

    assert decision.action == "deny"
    assert decision.failure_code == "GUARD_EVALUATION_FAILED"


@pytest.mark.asyncio
async def test_repeatable_progress_tool_can_poll_without_review():
    model = ReviewModel()
    state = ToolLoopState([{"role": "user", "content": "等待后台构建"}])
    guard = GoalProgressGuard(
        state,
        model,
        AllowAllCallGuard(),
        frozenset({"task_status"}),
    )

    decision = await guard.evaluate(
        ToolContext("run"),
        "task_status",
        {"task_id": "8d0d73ea-e890-4ad7-a9d0-0d69af118501"},
        "poll",
        4,
    )

    assert decision.action == "allow"
    assert model.calls == []
