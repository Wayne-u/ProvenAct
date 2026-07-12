from __future__ import annotations

from dataclasses import dataclass


LOCAL_CONTEXT_LIMIT = 16_000


@dataclass(frozen=True)
class ModelBudget:
    budget_type: str
    evidence_tokens: int
    history_tokens: int
    output_tokens: int


REMOTE_CHAT_BUDGETS = {
    "fact": ModelBudget("chat_fact", 8_000, 4_000, 2_500),
    "summary": ModelBudget("chat_summary", 16_000, 8_000, 4_000),
    "procedural": ModelBudget("chat_procedural", 16_000, 8_000, 4_000),
    "code": ModelBudget("chat_code", 16_000, 8_000, 4_000),
    "comparison": ModelBudget("chat_comparison", 32_000, 12_000, 6_000),
    "exploratory": ModelBudget("chat_exploratory", 32_000, 12_000, 6_000),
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


def chat_budget(context_window: int | None, intent: str) -> ModelBudget:
    if (context_window or 12_000) <= LOCAL_CONTEXT_LIMIT:
        budget = ModelBudget("chat_local_12k", 5_500, 800, 2_000)
    else:
        budget = REMOTE_CHAT_BUDGETS.get(intent, REMOTE_CHAT_BUDGETS["summary"])
    return _fit_to_context(context_window, budget)


def agent_decision_budget(context_window: int | None) -> ModelBudget:
    context = context_window or 12_000
    input_tokens = (
        20_000
        if context > LOCAL_CONTEXT_LIMIT
        else max(6_000, context - 4_000)
    )
    return _fit_to_context(
        context_window,
        ModelBudget(
            "agent_decision",
            4_000,
            input_tokens - 4_000,
            1_600,
        ),
    )


def agent_final_budget(context_window: int | None) -> ModelBudget:
    if (context_window or 12_000) <= LOCAL_CONTEXT_LIMIT:
        budget = ModelBudget("agent_final_local_12k", 5_500, 0, 4_000)
    else:
        budget = ModelBudget("agent_final", 64_000, 12_000, 8_000)
    return _fit_to_context(context_window, budget)
