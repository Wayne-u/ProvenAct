from __future__ import annotations

import json

from sqlalchemy import select

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, utcnow
from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.artifacts import artifact_writer
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.doom_loop import DoomLoopGuard
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopState
from app.features.models.client import ModelClient
from app.features.projects.shell_policy import ShellPolicyDocument
from app.features.tools.shell_permission import ShellPermissionPolicy, group_conversation_grants
from app.features.chat.citations import used_citations
from app.features.chat.context.models import ModelCallUsage
from app.features.chat.context.tail import (
    ExecutionRef,
    apply_tail_to_state,
    microcompact_tail,
    tail_from_state,
    tail_token_count,
)
from app.features.chat.workspace.ledger import build_execution_ledger
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.chat.runs.models import (
    ConversationPermissionGrant,
    ConversationRun,
    ToolApproval,
    ToolExecution,
)
from app.features.chat.runs.events import add_event, narrative_observer, tool_observer
from app.features.chat.runs.lifecycle import mark_run_canceled, mark_run_failed
from app.features.chat.scope import RunScopeSnapshot, knowledge_tool_scopes, validate_persisted_scope
from app.features.chat.runs.finalizer import write_incomplete_answer
from app.features.chat.runs.tool_session import prepare_chat_tool_session

def _set_loop_usage(run: ConversationRun, state: ToolLoopState) -> None:
    run.input_tokens = state.input_tokens
    run.output_tokens = state.output_tokens
    run.reasoning_tokens = state.reasoning_tokens
    run.cached_input_tokens = state.cached_input_tokens
    run.model_calls = state.model_calls
    run.peak_input_tokens = state.peak_input_tokens


def _store_call_usages(session, run: ConversationRun, state: ToolLoopState) -> None:
    if not run.generation_id:
        return
    existing = set(
        session.scalars(
            select(ModelCallUsage.call_index).where(ModelCallUsage.run_id == run.id)
        )
    )
    profile = session.get(ModelProfile, run.model_profile_id)
    if not profile:
        return
    previous = session.scalar(
        select(ModelCallUsage)
        .where(
            ModelCallUsage.conversation_id == run.conversation_id,
            ModelCallUsage.provider == profile.provider,
            ModelCallUsage.model == profile.model,
        )
        .order_by(ModelCallUsage.created_at.desc(), ModelCallUsage.call_index.desc())
    )
    additions = []
    for index, usage in enumerate(state.call_usages, 1):
        if index in existing:
            continue
        prefix_hash = str(usage.get("prefix_hash") or state.prefix_hash)
        cold_start_reason = (
            "first_observed_call"
            if previous is None
            else "stable_prefix_changed"
            if previous.prefix_hash != prefix_hash
            else ""
        )
        item = ModelCallUsage(
            conversation_id=run.conversation_id,
            run_id=run.id,
            generation_id=run.generation_id,
            call_index=index,
            provider=profile.provider,
            model=profile.model,
            purpose=str(usage.get("purpose") or "tool_decision"),
            input_tokens=max(0, int(usage.get("input_tokens", 0) or 0)),
            cached_input_tokens=max(
                0, int(usage.get("cached_input_tokens", 0) or 0)
            ),
            output_tokens=max(0, int(usage.get("output_tokens", 0) or 0)),
            latency_ms=max(0, int(usage.get("latency_ms", 0) or 0)),
            prefix_hash=prefix_hash,
            cold_start_reason=cold_start_reason,
        )
        additions.append(item)
        previous = item
    session.add_all(additions)


def _persist_loop_metrics(
    run_id: str,
    state: ToolLoopState,
    *,
    context_tail_tokens: int | None = None,
) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled"}:
            return
        _set_loop_usage(run, state)
        _store_call_usages(session, run, state)
        run.tool_calls_used = max(run.tool_calls_used, state.tool_calls_used)
        if context_tail_tokens is not None:
            run.context_tail_tokens = context_tail_tokens
        session.commit()


def _execution_refs(session, run_id: str) -> dict[str, ExecutionRef]:
    refs = {}
    for execution in session.scalars(
        select(ToolExecution).where(ToolExecution.run_id == run_id)
    ):
        result = json.loads(execution.result_json or "{}")
        refs[execution.call_id] = ExecutionRef(
            execution.id,
            bool(result.get("artifact_path")),
        )
    return refs


def loop_state_observer(run_id: str, hard_limit: int):
    async def observe(state: ToolLoopState, _current_tokens: int) -> None:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled"}:
                return
            tail = tail_from_state(state.groups, _execution_refs(session, run_id))
            apply_tail_to_state(tail, state.groups)
            tokens = tail_token_count(tail)
            _set_loop_usage(run, state)
            _store_call_usages(session, run, state)
            run.tool_calls_used = max(run.tool_calls_used, state.tool_calls_used)
            run.context_tail_json = tail.model_dump_json()
            run.context_tail_tokens = tokens
            session.commit()

        settings = get_settings()
        compacted = microcompact_tail(
            tail,
            trigger_tokens=settings.chat_tool_soft_max_tokens,
            trigger_calls=settings.chat_tool_compact_trigger_calls,
            target_tokens=min(settings.chat_tool_compact_target_tokens, hard_limit),
            recent_protected_groups=settings.chat_tool_compact_protected_groups,
            minimum_savings=settings.chat_tool_compact_min_savings_tokens,
            hard_limit=hard_limit,
        )
        if not compacted.changed:
            return
        apply_tail_to_state(compacted.tail, state.groups)
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled"}:
                return
            run.context_tail_json = compacted.tail.model_dump_json()
            run.context_tail_tokens = compacted.after_tokens
            add_event(
                session,
                run.id,
                "context_compaction",
                "工具上下文已执行 L1 压缩",
                detail=(
                    f"{compacted.before_tokens} -> {compacted.after_tokens} tokens；"
                    f"压缩 {compacted.compacted_groups} 组，"
                    f"保护 {compacted.protected_groups} 组。"
                ),
            )
            session.commit()

    return observe


def _persist_incomplete_answer(
    run_id: str,
    *,
    answer: str,
    citations: list[dict[str, object]],
    loop: ToolLoopState,
    tool_calls_used: int,
    context_tail_tokens: int,
    stop_reason: str,
    stop_detail: str,
) -> None:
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
        detail = f"工具运行因 {stop_reason} 停止，任务未完成"
        if stop_detail:
            detail += f"：{stop_detail}"
        _set_loop_usage(run, loop)
        _store_call_usages(session, run, loop)
        run.tool_calls_used = max(run.tool_calls_used, tool_calls_used)
        run.context_tail_tokens = context_tail_tokens
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        add_event(
            session,
            run.id,
            "incomplete_answer",
            "已生成未完成说明",
            status="failed",
            detail="该说明来自投影执行账本，运行状态保持失败。",
        )
        mark_run_failed(session, run, assistant, detail)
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
        user_goal = user_message.content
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
        mutation_recorder=WorkspaceMutationRecorder(workspace),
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
            narrative=narrative_observer(run_id),
            tool_policy=tool_session.tool_policy,
            required_first_tool_names=tool_session.required_first_tool_names,
            max_calls_per_round=get_settings().chat_tool_max_calls_per_round,
            max_single_tool_result_tokens=get_settings().chat_tool_result_max_tokens,
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
            state_observer=loop_state_observer(
                run_id,
                tool_session.max_tool_result_tokens,
            ),
        )
    except Exception:
        _persist_loop_metrics(run_id, tool_session.state)
        raise
    _persist_loop_metrics(
        run_id,
        loop.state,
        context_tail_tokens=loop.tool_current_tokens,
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
        incomplete_stop = loop.stop_reason in {
            "round_limit",
            "budget_exhausted",
            "policy_stop",
        }
        if incomplete_stop:
            with SessionLocal() as session:
                ledger = build_execution_ledger(session, run_id, user_goal, loop)
            loop = await write_incomplete_answer(
                client,
                loop,
                ledger,
                tool_session.max_output_tokens,
            )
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
            context_tail_tokens=loop.tool_current_tokens,
        )
        raise
    if incomplete_stop:
        _persist_incomplete_answer(
            run_id,
            answer=answer,
            citations=citations,
            loop=loop.state,
            tool_calls_used=loop.tool_calls_used,
            context_tail_tokens=loop.tool_current_tokens,
            stop_reason=loop.stop_reason,
            stop_detail=loop.stop_detail,
        )
        return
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
        _store_call_usages(session, run, loop.state)
        run.tool_calls_used = max(run.tool_calls_used, loop.tool_calls_used)
        run.context_tail_tokens = loop.tool_current_tokens
        run.tool_checkpoint_json = "{}"
        run.finished_at = utcnow()
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "回答已生成")
        add_event(session, run.id, "done", "智能聊天完成")
        session.commit()
