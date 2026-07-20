from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import stable_prefix_hash
from app.runtime.tools.contracts import ToolRegistry, ToolSpec
from app.runtime.tools.state import ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.runs.models import ConversationRun


class _Checkpoint(BaseModel):
    version: Literal[2] = 2
    state: dict[str, Any]
    tool_names: tuple[str, ...]
    tool_policy: Literal["disabled", "auto", "required"]
    required_first_tool_names: tuple[str, ...] = ()
    max_rounds: int = Field(gt=0)
    max_tool_calls: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    max_tool_result_tokens: int = Field(ge=0)
    max_context_tokens: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_contract(self) -> "_Checkpoint":
        names = set(self.tool_names)
        if len(names) != len(self.tool_names):
            raise ValueError("审批检查点包含重复工具")
        if not set(self.required_first_tool_names).issubset(names):
            raise ValueError("审批检查点的首轮工具不在注册表中")
        try:
            ToolLoopState.from_dict(self.state)
        except TypeError as exc:
            raise ValueError("审批检查点状态无效") from exc
        return self


@dataclass(frozen=True)
class ChatToolSession:
    registry: ToolRegistry
    state: ToolLoopState
    tool_policy: Literal["disabled", "auto", "required"]
    required_first_tool_names: frozenset[str]
    max_rounds: int
    max_tool_calls: int
    max_output_tokens: int
    max_tool_result_tokens: int
    max_context_tokens: int
    resumed: bool

    def checkpoint_json(self, state: ToolLoopState) -> str:
        return _Checkpoint(
            state=state.to_dict(),
            tool_names=tuple(sorted(self.registry.names)),
            tool_policy=self.tool_policy,
            required_first_tool_names=tuple(sorted(self.required_first_tool_names)),
            max_rounds=self.max_rounds,
            max_tool_calls=self.max_tool_calls,
            max_output_tokens=self.max_output_tokens,
            max_tool_result_tokens=self.max_tool_result_tokens,
            max_context_tokens=self.max_context_tokens,
        ).model_dump_json()


def _checkpoint_registry(checkpoint: _Checkpoint, candidates: list[ToolSpec]) -> ToolRegistry:
    by_name = {spec.name: spec for spec in candidates}
    missing = set(checkpoint.tool_names) - set(by_name)
    if missing:
        raise RuntimeError(f"审批检查点工具不可恢复：{', '.join(sorted(missing))}")
    return ToolRegistry([by_name[name] for name in checkpoint.tool_names])


def prepare_chat_tool_session(
    session: Session,
    *,
    run: ConversationRun,
    conversation: Conversation,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    profile: ModelProfile,
    user_message: Message,
    workspace: Workspace,
    knowledge_required: bool,
    workspace_paths: tuple[str, ...],
) -> ChatToolSession:
    folder_ids = [
        folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
    ]
    workspace_specs = chat_workspace_tools(
        workspace,
        shell_enabled=bool(run.shell_policy_json),
    )
    raw_checkpoint = json.loads(run.tool_checkpoint_json or "{}")
    if raw_checkpoint:
        checkpoint = _Checkpoint.model_validate(raw_checkpoint)
        return ChatToolSession(
            _checkpoint_registry(
                checkpoint,
                [*knowledge_tools(knowledge_scopes), *workspace_specs],
            ),
            ToolLoopState.from_dict(checkpoint.state),
            checkpoint.tool_policy,
            frozenset(checkpoint.required_first_tool_names),
            checkpoint.max_rounds,
            checkpoint.max_tool_calls,
            checkpoint.max_output_tokens,
            checkpoint.max_tool_result_tokens,
            checkpoint.max_context_tokens,
            True,
        )

    prepared = prepare_chat_context(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=user_message.content,
        current_message_id=user_message.id,
        thinking_effort=run.thinking_effort,
        folder_ids=folder_ids,
        knowledge_required=knowledge_required,
        workspace_paths=workspace_paths,
        extra_tools=tuple(workspace_specs),
    )
    state = ToolLoopState(
        prepared.messages,
        prefix_hash=stable_prefix_hash(
            prepared.messages,
            prepared.registry.definitions(),
        ),
    )
    return ChatToolSession(
        prepared.registry,
        state,
        prepared.tool_policy,
        prepared.required_first_tool_names,
        get_settings().chat_tool_max_rounds,
        run.max_tool_calls,
        prepared.limits.output_tokens,
        prepared.limits.tool_hard_tokens,
        prepared.limits.input_tokens - prepared.tool_schema_tokens,
        False,
    )
