from __future__ import annotations

import json
from pathlib import Path


def _json(value: str):
    return json.loads(value)


def collect_conversation_evidence(conversation_id: str) -> dict:
    from sqlalchemy import select

    from app.features.chat.context.models import (
        ContextFact,
        ContextGeneration,
        ModelCallUsage,
    )
    from app.features.chat.runs.audit import parse_tool_argument_audit
    from app.features.chat.runs.models import (
        ConversationRun,
        RunEvent,
        ToolApproval,
        ToolExecution,
        WorkspacePatch,
    )
    from app.features.tasks.models import RuntimeTask
    from app.persistence.database import SessionLocal
    from app.persistence.models import Message

    with SessionLocal() as session:
        runs = list(
            session.scalars(
                select(ConversationRun)
                .where(ConversationRun.conversation_id == conversation_id)
                .order_by(ConversationRun.created_at, ConversationRun.id)
            )
        )
        run_ids = [item.id for item in runs]
        generations = list(
            session.scalars(
                select(ContextGeneration)
                .where(ContextGeneration.conversation_id == conversation_id)
                .order_by(ContextGeneration.generation)
            )
        )
        facts = {
            item.id: item.text
            for item in session.scalars(
                select(ContextFact).where(ContextFact.conversation_id == conversation_id)
            )
        }
        calls = list(
            session.scalars(
                select(ModelCallUsage)
                .where(ModelCallUsage.conversation_id == conversation_id)
                .order_by(ModelCallUsage.created_at, ModelCallUsage.call_index)
            )
        )
        tools = list(
            session.scalars(
                select(ToolExecution)
                .where(ToolExecution.run_id.in_(run_ids))
                .order_by(ToolExecution.created_at, ToolExecution.id)
            )
        )
        tasks = list(
            session.scalars(
                select(RuntimeTask)
                .where(RuntimeTask.run_id.in_(run_ids))
                .order_by(RuntimeTask.created_at, RuntimeTask.id)
            )
        )
        approvals = list(
            session.scalars(
                select(ToolApproval)
                .where(ToolApproval.run_id.in_(run_ids))
                .order_by(ToolApproval.created_at, ToolApproval.id)
            )
        )
        events = list(
            session.scalars(
                select(RunEvent)
                .where(RunEvent.run_id.in_(run_ids))
                .order_by(RunEvent.id)
            )
        )
        patches = list(
            session.scalars(
                select(WorkspacePatch)
                .where(WorkspacePatch.run_id.in_(run_ids))
                .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
            )
        )
        messages = {
            item.id: item
            for item in session.scalars(
                select(Message).where(Message.conversation_id == conversation_id)
            )
        }
        run_records = []
        for run in runs:
            user = messages.get(run.user_message_id)
            assistant = messages.get(run.assistant_message_id)
            scope = _json(run.scope_json)
            project_instructions = scope.get("project_instructions") or {}
            run_records.append(
                {
                    "id": run.id,
                    "status": run.status,
                    "error": run.error or "",
                    "prompt": user.content if user else "",
                    "answer": assistant.content if assistant else "",
                    "generation_id": run.generation_id,
                    "initial_generation_id": run.initial_generation_id,
                    "context_epoch": run.context_epoch,
                    "agent_mode": run.agent_mode,
                    "context_used_tokens": run.context_used_tokens,
                    "model_calls": run.model_calls,
                    "tool_calls": run.tool_calls_used,
                    "input_tokens": run.input_tokens,
                    "cached_input_tokens": run.cached_input_tokens,
                    "output_tokens": run.output_tokens,
                    "peak_input_tokens": run.peak_input_tokens,
                    "context_tail_tokens": run.context_tail_tokens,
                    "tool_schema_hash": run.tool_schema_hash,
                    "tool_protocol_version": run.tool_protocol_version,
                    "active_skill": _json(run.active_skill_json),
                    "project_instructions": {
                        key: project_instructions.get(key)
                        for key in ("path", "sha256", "byte_count")
                    },
                    "started_at": run.started_at.isoformat() if run.started_at else "",
                    "finished_at": run.finished_at.isoformat() if run.finished_at else "",
                }
            )
        generation_records = []
        for generation in generations:
            fact_ids = _json(generation.active_fact_ids_json)
            generation_records.append(
                {
                    "id": generation.id,
                    "generation": generation.generation,
                    "parent_id": generation.parent_generation_id,
                    "reason": generation.reason,
                    "source_run_id": generation.source_run_id,
                    "before_tokens": generation.before_tokens,
                    "after_tokens": generation.after_tokens,
                    "trigger_tokens": generation.trigger_tokens,
                    "target_tokens": generation.target_tokens,
                    "actual_ratio": generation.actual_ratio,
                    "stable_prefix_hash": generation.stable_prefix_hash,
                    "state": _json(generation.current_state_json),
                    "rollup": _json(generation.rollup_json),
                    "facts": [facts[item] for item in fact_ids if item in facts],
                }
            )
        call_records = [
            {
                "run_id": item.run_id,
                "generation_id": item.generation_id,
                "index": item.call_index,
                "provider": item.provider,
                "model": item.model,
                "purpose": item.purpose,
                "input_tokens": item.input_tokens,
                "cached_input_tokens": item.cached_input_tokens,
                "output_tokens": item.output_tokens,
                "latency_ms": item.latency_ms,
                "prefix_hash": item.prefix_hash,
                "cold_start_reason": item.cold_start_reason,
            }
            for item in calls
        ]
        tool_records = []
        for item in tools:
            result = _json(item.result_json)
            tool_records.append(
                {
                    "id": item.id,
                    "run_id": item.run_id,
                    "call_id": item.call_id,
                    "name": item.tool_name,
                    "effect": item.effect,
                    "status": item.status,
                    "arguments": parse_tool_argument_audit(
                        item.arguments_json
                    ).arguments,
                    "elapsed_ms": item.elapsed_ms,
                    "error": item.error or "",
                    "error_code": item.error_code,
                    "artifact_path": result.get("artifact_path") or "",
                    "truncated": bool(result.get("truncated")),
                    "shell_version": str(result.get("shell_version") or ""),
                    "created_at": item.created_at.isoformat(),
                    "finished_at": (
                        item.finished_at.isoformat() if item.finished_at else ""
                    ),
                }
            )
        return {
            "conversation_id": conversation_id,
            "runs": run_records,
            "generations": generation_records,
            "calls": call_records,
            "tools": tool_records,
            "tasks": [
                {
                    "id": item.id,
                    "run_id": item.run_id,
                    "kind": item.kind,
                    "status": item.status,
                    "shell_version": str(
                        (_json(item.result_json) or {}).get("shell_version") or ""
                    ),
                    "started_at": (
                        item.started_at.isoformat() if item.started_at else ""
                    ),
                    "finished_at": (
                        item.finished_at.isoformat() if item.finished_at else ""
                    ),
                }
                for item in tasks
            ],
            "patches": [
                {
                    "run_id": item.run_id,
                    "tool_execution_id": item.tool_execution_id,
                    "path": item.path,
                    "change_type": item.change_type,
                    "before_sha256": item.before_sha256,
                    "after_sha256": item.after_sha256,
                }
                for item in patches
            ],
            "approvals": [
                {
                    "run_id": item.run_id,
                    "tool": item.tool_name,
                    "status": item.status,
                    "decision": item.decision,
                    "risk_types": _json(item.risk_types_json),
                    "targets": _json(item.targets_json),
                }
                for item in approvals
            ],
            "events": [
                {
                    "run_id": item.run_id,
                    "event_type": item.event_type,
                    "status": item.status,
                    "tool_execution_id": item.tool_execution_id or "",
                    "created_at": item.created_at.isoformat(),
                }
                for item in events
            ],
        }


def save_evidence(path: Path, evidence: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)
