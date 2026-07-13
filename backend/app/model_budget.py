from __future__ import annotations

from dataclasses import dataclass

from .config import get_settings


LOCAL_CONTEXT_LIMIT = 16_000


@dataclass(frozen=True)
class ModelBudget:
    budget_type: str
    evidence_tokens: int
    history_tokens: int
    output_tokens: int


REMOTE_CHAT_FACTORS = {
    "fact": (1 / 4, 1 / 3, 5 / 12),
    "summary": (1 / 2, 2 / 3, 2 / 3),
    "procedural": (1 / 2, 2 / 3, 2 / 3),
    "code": (1 / 2, 2 / 3, 2 / 3),
    "comparison": (1, 1, 1),
    "exploratory": (1, 1, 1),
}


def _fit_to_context(context_window: int | None, budget: ModelBudget) -> ModelBudget:
    context = context_window or 12_000
    output = min(budget.output_tokens, max(1_000, context // 3))
    available_input = max(1_000, context - output - 1_000)
    planned_input = budget.evidence_tokens + budget.history_tokens
    if planned_input <= available_input and output == budget.output_tokens:
        return budget
    evidence = int(budget.evidence_tokens * min(1, available_input / planned_input))
    return ModelBudget(
        budget.budget_type,
        evidence,
        available_input - evidence,
        output,
    )


def chat_budget(
    context_window: int | None,
    intent: str,
    thinking_enabled: bool = False,
) -> ModelBudget:
    settings = get_settings()
    if (context_window or 12_000) <= LOCAL_CONTEXT_LIMIT:
        output = (
            max(2_000, settings.context_thinking_output_tokens)
            if thinking_enabled
            else 2_000
        )
        budget = ModelBudget("chat_local_12k", 5_500, 800, output)
    else:
        evidence_factor, history_factor, output_factor = REMOTE_CHAT_FACTORS.get(
            intent, REMOTE_CHAT_FACTORS["summary"]
        )
        output = int(settings.context_chat_output_tokens * output_factor)
        if thinking_enabled:
            output = max(output, settings.context_thinking_output_tokens)
        budget = ModelBudget(
            f"chat_{intent}",
            int(settings.context_chat_evidence_tokens * evidence_factor),
            int(settings.context_chat_history_tokens * history_factor),
            output,
        )
    return _fit_to_context(context_window, budget)


def agent_decision_budget(
    context_window: int | None,
    thinking_enabled: bool = False,
) -> ModelBudget:
    settings = get_settings()
    context = context_window or 12_000
    remote = context > LOCAL_CONTEXT_LIMIT
    evidence = settings.context_agent_evidence_tokens if remote else 4_000
    history = settings.context_agent_history_tokens if remote else max(2_000, context - 8_000)
    output = settings.context_agent_output_tokens
    if thinking_enabled:
        output = max(output, settings.context_thinking_output_tokens)
    return _fit_to_context(
        context_window,
        ModelBudget(
            "agent_decision",
            evidence,
            history,
            output,
        ),
    )


def agent_final_budget(context_window: int | None) -> ModelBudget:
    settings = get_settings()
    if (context_window or 12_000) <= LOCAL_CONTEXT_LIMIT:
        budget = ModelBudget("agent_final_local_12k", 5_500, 0, 4_000)
    else:
        budget = ModelBudget(
            "agent_final",
            settings.context_agent_final_evidence_tokens,
            settings.context_agent_final_history_tokens,
            settings.context_agent_final_output_tokens,
        )
    return _fit_to_context(context_window, budget)
