from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.persistence.models import Conversation, Message
from app.ingestion.chunking import token_count
from app.runtime.context import serialized_tokens
from app.runtime.tools.artifacts import (
    artifact_metadata,
    clone_artifact,
    cloned_artifact_storage_key,
    delete_run_artifacts,
)
from app.features.chat.context.history import (
    GenerationHistoryProjection,
    ProjectedHistoryTurn,
    SESSION_MEMORY_PREFIX,
)
from app.features.chat.context.memory import ContextTail, RunHandoff
from app.features.chat.context.tail import tail_token_count
from app.features.chat.context.models import (
    ContextArtifact,
    ContextFact,
    ContextGeneration,
    ContextSegment,
    RunCheckpoint,
)
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.checkpoints import generation_context_json
from app.features.chat.context.memory import context_digest
from app.features.chat.runs.models import (
    ConversationRun,
    RunEvent,
    ToolExecution,
    WorkspacePatch,
)


@dataclass(frozen=True)
class ForkMaterialization:
    conversation: Conversation
    run_ids: tuple[str, ...]

    def discard_artifacts(self) -> None:
        delete_run_artifacts(list(self.run_ids))


def _remap_sources(value: object, message_ids: dict[str, str]) -> object:
    if isinstance(value, list):
        return [_remap_sources(item, message_ids) for item in value]
    if not isinstance(value, dict):
        return value
    mapped = {key: _remap_sources(item, message_ids) for key, item in value.items()}
    if isinstance(value.get("source_message_ids"), list):
        mapped["source_message_ids"] = [
            message_ids[source] for source in value["source_message_ids"]
        ]
    return mapped


def _remap_value(
    value: object,
    *,
    message_ids: dict[str, str],
    run_ids: dict[str, str],
    execution_ids: dict[str, str],
    storage_keys: dict[str, str],
) -> object:
    if isinstance(value, list):
        return [
            _remap_value(
                item,
                message_ids=message_ids,
                run_ids=run_ids,
                execution_ids=execution_ids,
                storage_keys=storage_keys,
            )
            for item in value
        ]
    if not isinstance(value, dict):
        return value
    mapped = {
        key: _remap_value(
            item,
            message_ids=message_ids,
            run_ids=run_ids,
            execution_ids=execution_ids,
            storage_keys=storage_keys,
        )
        for key, item in value.items()
    }
    if isinstance(value.get("source_message_ids"), list):
        mapped["source_message_ids"] = [message_ids[item] for item in value["source_message_ids"]]
    if isinstance(value.get("artifact_execution_ids"), list):
        mapped["artifact_execution_ids"] = [
            execution_ids[item] for item in value["artifact_execution_ids"]
        ]
    if isinstance(value.get("execution_id"), str):
        mapped["execution_id"] = execution_ids[value["execution_id"]]
    if isinstance(value.get("run_id"), str):
        mapped["run_id"] = run_ids[value["run_id"]]
    artifact_path = value.get("artifact_path")
    if isinstance(artifact_path, str) and artifact_path:
        mapped["artifact_path"] = storage_keys[artifact_path]
    return mapped


def _remap_json_text(text: str, **maps) -> str:
    value = json.loads(text)
    remapped = _remap_value(value, **maps)
    return json.dumps(remapped, ensure_ascii=False, separators=(",", ":"))


def _remap_message(message: dict, **maps) -> dict:
    remapped = dict(message)
    calls = remapped.get("tool_calls") or []
    if calls:
        remapped["tool_calls"] = [
            {
                **call,
                "function": {
                    **(call.get("function") or {}),
                    "arguments": _remap_json_text(
                        str((call.get("function") or {}).get("arguments") or "{}"),
                        **maps,
                    ),
                },
            }
            for call in calls
        ]
    content = str(remapped.get("content") or "")
    if remapped.get("role") == "tool":
        remapped["content"] = _remap_json_text(content, **maps)
    elif content.startswith(SESSION_MEMORY_PREFIX + "\n"):
        prefix, payload = content.split("\n", 1)
        remapped["content"] = prefix + "\n" + _remap_json_text(payload, **maps)
    return remapped


def _remap_tail(raw: str, **maps) -> str:
    tail = ContextTail.model_validate_json(raw)
    groups = []
    for group in tail.groups:
        assistant = _remap_message(group.assistant, **maps)
        results = [_remap_message(result, **maps) for result in group.results]
        groups.append(
            group.model_copy(
                update={
                    "assistant": assistant,
                    "results": results,
                    "artifact_execution_ids": [
                        maps["execution_ids"][item] for item in group.artifact_execution_ids
                    ],
                    "token_count": serialized_tokens([assistant, *results]),
                }
            )
        )
    return ContextTail(groups=groups).model_dump_json()


def _remap_handoff(raw: str, execution_ids: dict[str, str]) -> str:
    handoff = RunHandoff.model_validate_json(raw)
    return handoff.model_copy(
        update={
            "artifact_execution_ids": [
                execution_ids[item] for item in handoff.artifact_execution_ids
            ]
        }
    ).model_dump_json()


def fork_from_checkpoint(
    session: Session,
    source_conversation: Conversation,
    checkpoint: RunCheckpoint,
    *,
    workspace_consistent: bool,
) -> ForkMaterialization:
    source = session.get(ContextGeneration, checkpoint.generation_id)
    if not source or source.conversation_id != source_conversation.id:
        raise RuntimeError("检查点上下文代不存在")
    conversation = Conversation(
        project_id=source_conversation.project_id,
        title=f"{source_conversation.title} · Fork",
        chat_profile_id=checkpoint.model_profile_id,
        thinking_enabled=checkpoint.thinking_effort != "off",
        thinking_effort=checkpoint.thinking_effort,
        permission_mode=checkpoint.permission_mode,
        forked_from_conversation_id=source_conversation.id,
        forked_from_checkpoint_id=checkpoint.id,
    )
    session.add(conversation)
    session.flush()
    generation = initialize_conversation_context(session, conversation)

    source_messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == source_conversation.id,
                Message.branch_id == checkpoint.branch_id,
                Message.seq <= checkpoint.message_seq,
            )
            .order_by(Message.seq)
        )
    )
    message_ids: dict[str, str] = {}
    for item in source_messages:
        copied = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=item.seq,
            role=item.role,
            content=item.content,
            citations_json=item.citations_json,
            references_json=item.references_json,
            model_label=item.model_label,
            status=item.status,
            is_context_only=False,
            error=item.error,
        )
        session.add(copied)
        session.flush()
        message_ids[item.id] = copied.id

    source_runs = (
        list(
            session.scalars(
                select(ConversationRun)
                .join(Message, Message.id == ConversationRun.user_message_id)
                .where(
                    ConversationRun.conversation_id == source_conversation.id,
                    ConversationRun.branch_id == checkpoint.branch_id,
                    ConversationRun.user_message_id.in_(message_ids),
                )
                .order_by(Message.seq)
            )
        )
        if message_ids
        else []
    )
    run_ids: dict[str, str] = {}
    execution_ids: dict[str, str] = {}
    artifact_ids: dict[str, str] = {}
    storage_keys: dict[str, str] = {}
    copied_runs: list[tuple[ConversationRun, ConversationRun]] = []
    copied_executions: list[tuple[ToolExecution, ToolExecution]] = []
    artifacts_to_clone: list[tuple[str, str]] = []
    for item in source_runs:
        if item.assistant_message_id not in message_ids:
            continue
        copied = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=generation.id,
            initial_generation_id=generation.id,
            context_epoch=item.context_epoch,
            context_used_tokens=item.context_used_tokens,
            user_message_id=message_ids[item.user_message_id],
            assistant_message_id=message_ids[item.assistant_message_id],
            status=item.status,
            stage=item.stage,
            model_profile_id=item.model_profile_id,
            thinking_effort=item.thinking_effort,
            permission_mode=item.permission_mode,
            scope_json=item.scope_json,
            workspace_root=item.workspace_root,
            shell_policy_json=item.shell_policy_json,
            shell_policy_hash=item.shell_policy_hash,
            network_provider=item.network_provider,
            network_snapshot_json=item.network_snapshot_json,
            network_policy_hash=item.network_policy_hash,
            tool_schema_tokens=item.tool_schema_tokens,
            tool_schema_hash=item.tool_schema_hash,
            skill_catalog_json=item.skill_catalog_json,
            skill_catalog_tokens=item.skill_catalog_tokens,
            active_skill_json=item.active_skill_json,
            active_skill_tokens=item.active_skill_tokens,
            max_tool_calls=item.max_tool_calls,
            tool_calls_used=item.tool_calls_used,
            current_activity=item.current_activity,
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            reasoning_tokens=item.reasoning_tokens,
            cached_input_tokens=item.cached_input_tokens,
            model_calls=item.model_calls,
            peak_input_tokens=item.peak_input_tokens,
            context_tail_json=item.context_tail_json,
            context_tail_tokens=item.context_tail_tokens,
            context_handoff_json=item.context_handoff_json,
            context_handoff_tokens=item.context_handoff_tokens,
            context_handoff_group_seq=item.context_handoff_group_seq,
            tool_checkpoint_json=item.tool_checkpoint_json,
            code_validation_stale=not workspace_consistent,
            error=item.error,
            started_at=item.started_at,
            finished_at=item.finished_at,
        )
        session.add(copied)
        session.flush()
        run_ids[item.id] = copied.id
        copied_runs.append((item, copied))

        for execution in session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == item.id)
            .order_by(ToolExecution.created_at, ToolExecution.id)
        ):
            copied_execution = ToolExecution(
                run_id=copied.id,
                call_id=execution.call_id,
                tool_name=execution.tool_name,
                effect=execution.effect,
                side_effect_started=execution.side_effect_started,
                arguments_json=execution.arguments_json,
                result_json=execution.result_json,
                citations_json=execution.citations_json,
                status=execution.status,
                elapsed_ms=execution.elapsed_ms,
                error=execution.error,
                created_at=execution.created_at,
                finished_at=execution.finished_at,
            )
            session.add(copied_execution)
            session.flush()
            execution_ids[execution.id] = copied_execution.id
            copied_executions.append((execution, copied_execution))
        for event in session.scalars(
            select(RunEvent).where(RunEvent.run_id == item.id).order_by(RunEvent.id)
        ):
            session.add(
                RunEvent(
                    run_id=copied.id,
                    event_type=event.event_type,
                    status=event.status,
                    title=event.title,
                    detail=event.detail,
                    tool_execution_id=(
                        execution_ids[event.tool_execution_id] if event.tool_execution_id else None
                    ),
                    fields_json=event.fields_json,
                    citations_json=event.citations_json,
                    created_at=event.created_at,
                )
            )
        for patch in session.scalars(
            select(WorkspacePatch)
            .where(WorkspacePatch.run_id == item.id)
            .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
        ):
            copied_execution_id = execution_ids.get(patch.tool_execution_id)
            if not copied_execution_id:
                raise RuntimeError("Fork WorkspacePatch 缺少 ToolExecution")
            session.add(
                WorkspacePatch(
                    run_id=copied.id,
                    tool_execution_id=copied_execution_id,
                    path=patch.path,
                    change_type=patch.change_type,
                    content_kind=patch.content_kind,
                    before_sha256=patch.before_sha256,
                    after_sha256=patch.after_sha256,
                    before_blob_id=patch.before_blob_id,
                    after_blob_id=patch.after_blob_id,
                    before_tree_id=patch.before_tree_id,
                    after_tree_id=patch.after_tree_id,
                    before_size=patch.before_size,
                    after_size=patch.after_size,
                    before_mtime_ns=patch.before_mtime_ns,
                    after_mtime_ns=patch.after_mtime_ns,
                    before_mode=patch.before_mode,
                    after_mode=patch.after_mode,
                    created_at=patch.created_at,
                )
            )

    source_fact_ids = json.loads(source.active_fact_ids_json)
    fact_artifact_ids = (
        set(
            session.scalars(
                select(ContextFact.evidence_artifact_id).where(
                    ContextFact.id.in_(source_fact_ids),
                    ContextFact.evidence_artifact_id.is_not(None),
                )
            )
        )
        if source_fact_ids
        else set()
    )
    source_artifacts = (
        list(
            session.scalars(
                select(ContextArtifact).where(
                    or_(
                        ContextArtifact.run_id.in_(run_ids),
                        ContextArtifact.id.in_(fact_artifact_ids),
                    )
                )
            )
        )
        if run_ids or fact_artifact_ids
        else []
    )
    for artifact in source_artifacts:
        if not artifact.run_id:
            raise RuntimeError("Fork Artifact 缺少源 Run")
        target_run_id = run_ids[artifact.run_id]
        metadata = artifact_metadata(artifact.storage_key, artifact.media_type)
        if metadata[:2] != (artifact.sha256, artifact.byte_count):
            raise RuntimeError("Fork 源 Artifact 校验失败")
        storage_key = cloned_artifact_storage_key(artifact.storage_key, target_run_id)
        copied_artifact = ContextArtifact(
            conversation_id=conversation.id,
            run_id=target_run_id,
            kind=artifact.kind,
            storage_key=storage_key,
            sha256=artifact.sha256,
            byte_count=artifact.byte_count,
            token_count=artifact.token_count,
            media_type=artifact.media_type,
            created_at=artifact.created_at,
        )
        session.add(copied_artifact)
        session.flush()
        artifact_ids[artifact.id] = copied_artifact.id
        storage_keys[artifact.storage_key] = storage_key
        artifacts_to_clone.append((artifact.storage_key, target_run_id))

    maps = {
        "message_ids": message_ids,
        "run_ids": run_ids,
        "execution_ids": execution_ids,
        "storage_keys": storage_keys,
    }
    for source_execution, copied_execution in copied_executions:
        copied_execution.result_json = _remap_json_text(source_execution.result_json, **maps)
    for source_run, copied_run in copied_runs:
        copied_run.context_tail_json = _remap_tail(source_run.context_tail_json, **maps)
        copied_run.context_tail_tokens = tail_token_count(
            ContextTail.model_validate_json(copied_run.context_tail_json)
        )
        copied_run.context_handoff_json = _remap_handoff(
            source_run.context_handoff_json,
            execution_ids,
        )
        copied_run.context_handoff_tokens = token_count(copied_run.context_handoff_json)

    segment_ids: list[str] = []
    source_segment_ids = json.loads(source.segment_ids_json)
    if source_segment_ids:
        for item in session.scalars(
            select(ContextSegment).where(ContextSegment.id.in_(source_segment_ids))
        ):
            copied = ContextSegment(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=generation.id,
                start_seq=item.start_seq,
                end_seq=item.end_seq,
                source_run_ids_json=json.dumps(
                    [run_ids[run_id] for run_id in json.loads(item.source_run_ids_json)]
                ),
                summary_json=json.dumps(
                    _remap_sources(json.loads(item.summary_json), message_ids),
                    ensure_ascii=False,
                ),
                token_count=item.token_count,
            )
            session.add(copied)
            session.flush()
            segment_ids.append(copied.id)

    fact_ids: list[str] = []
    if source_fact_ids:
        for item in session.scalars(select(ContextFact).where(ContextFact.id.in_(source_fact_ids))):
            copied = ContextFact(
                conversation_id=conversation.id,
                kind=item.kind,
                text=item.text,
                rationale=item.rationale,
                source_message_id=(
                    message_ids[item.source_message_id] if item.source_message_id else None
                ),
                source_run_id=(run_ids[item.source_run_id] if item.source_run_id else None),
                evidence_artifact_id=(
                    artifact_ids[item.evidence_artifact_id] if item.evidence_artifact_id else None
                ),
                created_generation_id=generation.id,
            )
            session.add(copied)
            session.flush()
            fact_ids.append(copied.id)

    generation.reason = "fork"
    generation.source_run_id = (
        run_ids[source.source_run_id] if source.source_run_id else None
    )
    generation.source_group_seq = source.source_group_seq
    generation.created_seq = checkpoint.message_seq
    generation.compacted_through_seq = source.compacted_through_seq
    generation.current_state_json = json.dumps(
        _remap_sources(json.loads(source.current_state_json), message_ids),
        ensure_ascii=False,
    )
    generation.rollup_json = json.dumps(
        _remap_sources(json.loads(source.rollup_json), message_ids),
        ensure_ascii=False,
    )
    generation.active_fact_ids_json = json.dumps(fact_ids)
    generation.segment_ids_json = json.dumps(segment_ids)
    generation.anchor_message_ids_json = json.dumps(
        [message_ids[item] for item in json.loads(source.anchor_message_ids_json)]
    )
    generation.raw_tail_message_ids_json = json.dumps(
        [message_ids[item] for item in json.loads(source.raw_tail_message_ids_json)]
    )
    source_projection = GenerationHistoryProjection.model_validate_json(
        source.history_projection_json
    )
    projection = GenerationHistoryProjection(
        turns=[
            ProjectedHistoryTurn(
                run_id=run_ids[turn.run_id],
                messages=[_remap_message(message, **maps) for message in turn.messages],
            )
            for turn in source_projection.turns
        ]
    )
    generation.history_projection_json = projection.model_dump_json()
    stable = json.dumps(
        {
            "state": json.loads(generation.current_state_json),
            "rollup": json.loads(generation.rollup_json),
            "projection": projection.model_dump(mode="json"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    generation.stable_prefix_hash = hashlib.sha256(stable.encode("utf-8")).hexdigest()
    generation.rules_hash = source.rules_hash
    generation.tool_schema_hash = source.tool_schema_hash
    generation.model_profile_id = checkpoint.model_profile_id
    context_tokens = token_count(stable)
    generation.before_tokens = context_tokens
    generation.after_tokens = context_tokens
    generation.trigger_tokens = source.trigger_tokens
    generation.target_tokens = source.target_tokens
    generation.actual_ratio = 0
    generation.target_ratio = source.target_ratio
    generation.protected_floor = source.protected_floor
    copied_head_run_id = run_ids.get(checkpoint.run_id)
    if not copied_head_run_id:
        raise RuntimeError("Fork 检查点 Head Run 不可见")
    conversation.active_head_run_id = copied_head_run_id
    conversation.next_message_seq = checkpoint.message_seq + 1
    session.flush()
    copied_head = session.get(ConversationRun, copied_head_run_id)
    copied_checkpoint = RunCheckpoint(
        conversation_id=conversation.id,
        run_id=copied_head.id,
        branch_id=conversation.current_branch_id,
        generation_id=generation.id,
        active_head_run_id=copied_head.id,
        message_seq=checkpoint.message_seq,
        model_profile_id=checkpoint.model_profile_id,
        thinking_effort=checkpoint.thinking_effort,
        scope_json=checkpoint.scope_json,
        workspace_root=checkpoint.workspace_root,
        workspace_tree_id=checkpoint.workspace_tree_id,
        workspace_digest=checkpoint.workspace_digest,
        git_head=checkpoint.git_head,
        changed_paths_json=checkpoint.changed_paths_json,
        context_digest=context_digest(
            generation_id=generation.id,
            message_seq=checkpoint.message_seq,
            generation_context_json=generation_context_json(generation),
            tail_json=copied_head.context_tail_json,
            handoff_json=copied_head.context_handoff_json,
        ),
        context_revision=conversation.context_revision,
    )
    session.add(copied_checkpoint)
    try:
        for storage_key, target_run_id in artifacts_to_clone:
            copied_key = clone_artifact(storage_key, target_run_id)
            expected = storage_keys[storage_key]
            if copied_key != expected:
                raise RuntimeError("Fork Artifact 存储标识不一致")
    except Exception:
        delete_run_artifacts(list(run_ids.values()))
        raise
    return ForkMaterialization(conversation, tuple(run_ids.values()))
