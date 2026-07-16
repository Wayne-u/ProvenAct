from __future__ import annotations

import json
import logging

from sqlalchemy import select

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import Conversation, Message, ModelProfile, utcnow
from ...runtime.internal_protocol import contains_internal_tool_protocol
from ...runtime.tool_artifacts import artifact_writer
from ...runtime.tool_contracts import ToolContext
from ...runtime.doom_loop import DoomLoopGuard
from ...runtime.tool_loop import run_tool_loop
from ...runtime.tool_runtime import ToolRuntime
from ...runtime.tool_state import ToolLoopState
from ..models.client import ModelClient
from ..projects.shell_policy import ShellPolicyDocument
from ..tools.shell_permission import ShellPermissionPolicy, group_conversation_grants
from .citations import used_citations
from .memory import maintain_conversation_memory, record_memory_maintenance
from .models import ConversationPermissionGrant, ConversationRun, ToolApproval
from .run_events import add_event, tool_observer
from .run_lifecycle import mark_run_canceled
from .scope import RunScopeSnapshot, knowledge_tool_scopes, validate_persisted_scope
from .tool_finalizer import finalize_chat_answer
from .tool_session import prepare_chat_tool_session

logger = logging.getLogger(__name__)


def _set_loop_usage(run: ConversationRun, state: ToolLoopState) -> None:
    run.input_tokens = state.input_tokens
    run.output_tokens = state.output_tokens
    run.reasoning_tokens = state.reasoning_tokens
    run.cached_input_tokens = state.cached_input_tokens
    run.model_calls = state.model_calls
    run.peak_input_tokens = state.peak_input_tokens


def _persist_loop_metrics(
    run_id: str,
    state: ToolLoopState,
    *,
    tool_current_tokens: int | None = None,
) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled"}:
            return
        _set_loop_usage(run, state)
        run.tool_calls_used = max(run.tool_calls_used, state.tool_calls_used)
        if tool_current_tokens is not None:
            run.tool_current_tokens = tool_current_tokens
        session.commit()


def _record_protocol_correction(
    run_id: str,
    *,
    content_chars: int,
    finish_reason: str,
) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled", "failed"}:
            return
        run.current_activity = "正在校正模型输出格式"
        add_event(
            session,
            run.id,
            "model_output_correction",
            "模型输出格式校正",
            detail=(
                "工具决策响应包含内部协议，已丢弃该正文并进入一次无工具最终写作；"
                "未持久化协议原文。"
            ),
            fields=[
                {"label": "响应字符数", "value": str(content_chars)},
                {"label": "finish_reason", "value": finish_reason or "unknown"},
            ],
        )
        session.commit()


async def process_chat_run(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "queued":
            return
        conversation = session.get(Conversation, run.conversation_id)
        user_message = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        profile = session.get(ModelProfile, run.model_profile_id)
        if (
            not conversation
            or not user_message
            or not assistant
            or not profile
            or profile.kind != "chat"
            or not profile.is_enabled
        ):
            raise RuntimeError("聊天运行缺少必要数据")
        conversation_id = conversation.id
        scope = RunScopeSnapshot.model_validate_json(run.scope_json)
        workspace = validate_persisted_scope(
            session,
            conversation.project_id,
            scope,
            run.workspace_root,
        )
        knowledge_scopes = knowledge_tool_scopes(scope, profile.id)
        thinking_effort = run.thinking_effort
        tool_session = prepare_chat_tool_session(
            session,
            run=run,
            conversation=conversation,
            knowledge_scopes=knowledge_scopes,
            profile=profile,
            user_message=user_message,
            workspace=workspace,
            knowledge_required=scope.knowledge_explicit,
            workspace_paths=tuple(scope.workspace_paths),
        )
        registry = tool_session.registry
        approvals = list(
            session.scalars(select(ToolApproval).where(ToolApproval.run_id == run.id))
        )
        approved_call_ids = frozenset(
            item.call_id for item in approvals if item.status == "approved"
        )
        rejected_call_ids = frozenset(
            item.call_id for item in approvals if item.status == "rejected"
        )
        policy_document = (
            ShellPolicyDocument.model_validate_json(run.shell_policy_json)
            if run.shell_policy_json
            else None
        )
        grants = list(
            session.scalars(
                select(ConversationPermissionGrant).where(
                    ConversationPermissionGrant.conversation_id == conversation.id,
                    ConversationPermissionGrant.policy_hash == run.shell_policy_hash,
                )
            )
        ) if policy_document else []
        context = ToolContext(run.id)
        run.status = "running"
        run.stage = "chatting"
        run.started_at = run.started_at or utcnow()
        run.current_activity = (
            "模型正在判断是否需要工具" if registry.names else "模型正在回答"
        )
        assistant.status = "running"
        add_event(
            session,
            run.id,
            "stage",
            "审批后继续执行" if tool_session.resumed else "开始智能聊天",
            status="running",
        )
        session.commit()

    client = ModelClient(profile)
    grant_patterns = group_conversation_grants(grants)
    runtime = ToolRuntime(
        registry,
        artifact_writer=artifact_writer(get_settings().chat_tool_result_max_tokens),
        policy=(
            ShellPermissionPolicy(
                workspace,
                policy_document,
                run.shell_policy_hash,
                grant_patterns,
            )
            if policy_document
            else None
        ),
        call_guard=(
            DoomLoopGuard(
                policy_document.permission.doom_loop,
                grant_patterns.get("doom_loop", ()),
                run.shell_policy_hash,
            )
            if policy_document
            else None
        ),
    )
    try:
        loop = await run_tool_loop(
            client,
            tool_session.state,
            runtime,
            context,
            max_rounds=tool_session.max_rounds,
            max_tool_calls=tool_session.max_tool_calls,
            max_output_tokens=tool_session.max_output_tokens,
            max_tool_result_tokens=tool_session.max_tool_result_tokens,
            max_context_tokens=tool_session.max_context_tokens,
            thinking_effort=thinking_effort,
            observer=tool_observer(run_id, registry),
            tool_policy=tool_session.tool_policy,
            required_first_tool_names=tool_session.required_first_tool_names,
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
        )
    except Exception:
        _persist_loop_metrics(run_id, tool_session.state)
        raise
    _persist_loop_metrics(
        run_id,
        loop.state,
        tool_current_tokens=loop.tool_current_tokens,
    )
    if loop.stop_reason == "approval_required":
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id) if run else None
            if not run or not assistant:
                return
            if run.status == "canceling":
                mark_run_canceled(session, run, assistant)
                session.commit()
                return
            if run.status == "canceled":
                return
            existing = set(
                session.scalars(
                    select(ToolApproval.call_id).where(ToolApproval.run_id == run.id)
                )
            )
            for item in loop.state.pending_approvals:
                if item["call_id"] in existing:
                    continue
                session.add(
                    ToolApproval(
                        run_id=run.id,
                        call_id=item["call_id"],
                        tool_name=item["tool_name"],
                        rule_key=item["rule_key"],
                        reason=item["reason"],
                        risk_types_json=json.dumps(item["risk_types"], ensure_ascii=False),
                        targets_json=json.dumps(item["targets"], ensure_ascii=False),
                        details_json=json.dumps(
                            {
                                "permission_requests": item["requests"],
                                "execution_context": item["execution_context"],
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
            run.status = "awaiting_approval"
            run.stage = "awaiting_approval"
            run.current_activity = "等待用户批准命令"
            run.tool_checkpoint_json = tool_session.checkpoint_json(loop.state)
            assistant.status = "running"
            add_event(
                session,
                run.id,
                "awaiting_approval",
                "命令正在等待批准",
                status="running",
                detail="批准或拒绝后将从当前工具批次继续，不会重新请求模型。",
            )
            session.commit()
        return
    try:
        protocol_completion = (
            loop.stop_reason == "completed"
            and contains_internal_tool_protocol(loop.content)
        )
        if protocol_completion:
            _record_protocol_correction(
                run_id,
                content_chars=len(loop.content),
                finish_reason=loop.finish_reason,
            )
            loop.content = ""
            loop = await finalize_chat_answer(client, loop, tool_session.max_output_tokens)
        elif loop.stop_reason not in {"completed", "terminal_tool"}:
            loop = await finalize_chat_answer(client, loop, tool_session.max_output_tokens)
        if contains_internal_tool_protocol(loop.content):
            raise RuntimeError("聊天回答包含内部工具协议")
        if loop.finish_reason == "length":
            raise RuntimeError("聊天回答达到模型输出上限，未持久化不完整内容")
        answer, citations = used_citations(loop.content, loop.citations)
        if not answer.strip():
            raise RuntimeError("聊天回答在引用校验后为空")
    except Exception:
        _persist_loop_metrics(
            run_id,
            loop.state,
            tool_current_tokens=loop.tool_current_tokens,
        )
        raise
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant:
            return
        if run.status == "canceling":
            mark_run_canceled(session, run, assistant)
            session.commit()
            return
        if run.status == "canceled":
            return
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = "回答完成"
        _set_loop_usage(run, loop.state)
        run.tool_calls_used = max(run.tool_calls_used, loop.tool_calls_used)
        run.tool_current_tokens = loop.tool_current_tokens
        run.tool_checkpoint_json = "{}"
        run.finished_at = utcnow()
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "回答已生成")
        add_event(session, run.id, "done", "智能聊天完成")
        memory_attempt_revision = run.attempt_revision
        session.commit()

    try:
        memory_result = await maintain_conversation_memory(conversation_id, profile)
    except Exception as exc:
        logger.exception("Conversation memory maintenance failed")
        record_memory_maintenance(
            run_id,
            expected_attempt_revision=memory_attempt_revision,
            error=exc,
        )
    else:
        record_memory_maintenance(
            run_id,
            expected_attempt_revision=memory_attempt_revision,
            result=memory_result,
        )
