from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from ..tools.code_read import code_read_tools
from ..tools.knowledge import knowledge_tools


class SubmitStepInput(BaseModel):
    outcome: Literal["completed", "insufficient"]
    summary: str = Field(min_length=4, max_length=3000)


async def submit_step(_context: ToolContext, value: BaseModel) -> ToolResult:
    params = SubmitStepInput.model_validate(value)
    label = "提交评审" if params.outcome == "completed" else "提交证据缺口"
    return ToolResult(
        {"outcome": params.outcome},
        label,
        [DisplayField("步骤结果", label)],
        terminal_content=params.summary,
        terminal=True,
    )


def _submit_fields(value: BaseModel) -> list[DisplayField]:
    params = SubmitStepInput.model_validate(value)
    return [
        DisplayField("结果", "完成" if params.outcome == "completed" else "证据不足"),
    ]


def research_registry(*, include_code: bool = False) -> ToolRegistry:
    submit = ToolSpec(
        name="submit_research_step",
        display_name="提前结束检索并提交评审",
        description=(
            "当验收条件均有直接证据覆盖，或具体证据缺口已经确认时，"
            "立即停止继续检索并提交当前步骤供 Reviewer 评审。"
        ),
        input_model=SubmitStepInput,
        handler=submit_step,
        format_parameters=_submit_fields,
        result_kind="control",
        budget_cost=0,
    )
    return ToolRegistry(
        [*knowledge_tools(), *(code_read_tools() if include_code else []), submit]
    )
