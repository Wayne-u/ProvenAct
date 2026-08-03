from __future__ import annotations

import json
import time
from pathlib import Path

from sqlalchemy import select

from app.features.chat.context.models import ModelCallUsage
from app.features.chat.followups.models import ConversationFollowUp, FollowUpAttachment
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.tasks.models import RuntimeTask
from app.persistence.database import SessionLocal


def _payload(
    content: str,
    *,
    composer_text: str | None = None,
    effort: str,
    permission: str,
    mentions: list[dict] | None = None,
    references: list[dict] | None = None,
    attachment_ordinals: list[int] | None = None,
    retained_attachments: list[dict] | None = None,
) -> dict:
    return {
        "content": content,
        "composer_text": composer_text or content,
        "mentions": mentions or [],
        "thinking_effort": effort,
        "permission_mode": permission,
        "references": references or [],
        "attachment_ordinals": attachment_ordinals or [],
        "retained_attachments": retained_attachments or [],
    }


def _enqueue(api, conversation_id: str, payload: dict, files=None) -> dict:
    response = api.request(
        "POST",
        f"/conversations/{conversation_id}/follow-ups",
        data={"payload": json.dumps(payload, ensure_ascii=False)},
        files=files,
    )
    return response.json()


def _wait_promoted(followup_id: str, timeout: float = 90) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with SessionLocal() as session:
            item = session.get(ConversationFollowUp, followup_id)
            if item and item.promoted_run_id:
                return item.promoted_run_id
        time.sleep(0.25)
    raise TimeoutError(f"排队消息未自动创建 Run: {followup_id}")


def _is_integration_command(command: str) -> bool:
    normalized = command.casefold()
    return "test_partner_integration" in normalized or (
        ("pytest" in normalized or "unittest" in normalized)
        and "test_reconciliation" not in normalized
    )


def _matching_shell_task(run_id: str) -> RuntimeTask | None:
    with SessionLocal() as session:
        tasks = session.scalars(
            select(RuntimeTask).where(
                RuntimeTask.run_id == run_id,
                RuntimeTask.kind == "shell_join",
            )
        )
        for task in tasks:
            plan = json.loads(task.execution_plan_json or "{}")
            command = str((plan.get("shell_plan") or {}).get("command") or "")
            if _is_integration_command(command):
                return task
    return None


def _wait_for_test_shell_task(api, run_id: str, timeout: float = 300) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = _matching_shell_task(run_id)
        if task:
            return task.id
        run = api.json("GET", f"/runs/{run_id}")
        if run["status"] in {"succeeded", "failed", "canceled"}:
            raise RuntimeError("模型未触发真实后台集成测试就结束了首轮")
        time.sleep(0.3)
    raise TimeoutError("模型没有在时限内触发后台集成测试")


def _wait_guidance_applied(api, run_id: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = api.json("GET", f"/runs/{run_id}/events")
        if any(event.get("event_type") == "guidance_applied" for event in events):
            return
        time.sleep(0.2)
    raise TimeoutError("引导没有在时限内生效")


def on_run_started(context: dict, state: dict, run: dict) -> None:
    api = context["api"]
    conversation_id = context["session_id"]
    evidence = state.setdefault("evidence", {})
    try:
        evidence["observed_shell_task_id"] = _wait_for_test_shell_task(api, run["id"])
        guide = _enqueue(
            api,
            conversation_id,
            _payload(
                "生产事故补充：order_id 只在单个 merchant 内唯一；聚合和幂等键必须隔离不同 merchant，不能让同号订单或 event_id 串账。请把这个约束纳入当前修复。",
                effort="low",
                permission="full_access",
            ),
        )
        blocked = api.client.post(
            f"/conversations/{conversation_id}/follow-ups",
            data={
                "payload": json.dumps(
                    _payload("不应占用第二个槽位", effort="low", permission="full_access"),
                    ensure_ascii=False,
                )
            },
        )
        steered = api.json(
            "POST",
            f"/runs/{run['id']}/steer",
            json={"followup_id": guide["id"], "generation_id": run["generation_id"]},
        )
        _wait_guidance_applied(api, run["id"])
        second = _enqueue(
            api,
            conversation_id,
            _payload(
                "合作方刚发来一份历史 CSV 样例。请评估现有 parse_partner_feed 是否能安全接入，并补齐兼容实现与测试。",
                effort="medium",
                permission="auto",
                attachment_ordinals=[1],
            ),
            [(
                "files",
                (
                    "partner-sample.csv",
                    b"partner,reference,event,sequence,type,value\nwest,100,evt-1,1,CAPTURE,8.40\n",
                    "text/csv",
                ),
            )],
        )
        editing = api.json(
            "POST",
            f"/conversations/{conversation_id}/follow-ups/{second['id']}/edit",
        )
        detail = blocked.json().get("detail", {})
        evidence.update(
            {
                "initial_run_id": run["id"],
                "guide_id": guide["id"],
                "second_id": second["id"],
                "slot_status": blocked.status_code,
                "slot_code": detail.get("code"),
                "steer_mode": steered["mode"],
                "editing_status": editing["status"],
            }
        )
    except Exception as error:
        evidence["setup_error"] = f"{type(error).__name__}: {error}"


def _save_edit(api, conversation_id: str, item: dict) -> dict:
    text = "需求有修订：结合 @src 和两个附件实现合作方 CSV 兼容；映射说明是权威版本。保持现有公开接口，加入覆盖异常行的测试。"
    start = text.index("@src")
    reference = {"kind": "workspace_path", "path": "src"}
    payload = _payload(
        "需求有修订：结合源码和两个附件实现合作方 CSV 兼容；映射说明是权威版本。保持现有公开接口，加入覆盖异常行的测试。",
        composer_text=text,
        effort="high",
        permission="ask",
        mentions=[{"start": start, "end": start + 4, "label": "src", "reference": reference}],
        references=[reference],
        attachment_ordinals=[2],
        retained_attachments=[{"id": item["attachments"][0]["id"], "ordinal": 1}],
    )
    response = api.request(
        "PUT",
        f"/conversations/{conversation_id}/follow-ups/{item['id']}",
        data={"payload": json.dumps(payload, ensure_ascii=False)},
        files=[(
            "files",
            (
                "mapping-note.txt",
                (
                    b"Authoritative mapping:\npartner -> merchant_id\nreference -> order_id\n"
                    b"event -> event_id\nsequence -> version (integer)\ntype -> kind (lowercase)\n"
                    b"value -> amount\n"
                ),
                "text/plain",
            ),
        )],
    )
    return response.json()


def after_round(context: dict, state: dict, _result) -> None:
    api = context["api"]
    conversation_id = context["session_id"]
    evidence = state.setdefault("evidence", {})
    output = Path(context["workspace"]) / "out" / "harness-evidence.json"
    try:
        queued = api.json("GET", f"/conversations/{conversation_id}/follow-ups")
        second = next(item for item in queued if item["id"] == evidence["second_id"])
        time.sleep(2)
        with SessionLocal() as session:
            before_save_runs = session.scalar(
                select(ConversationRun)
                .where(ConversationRun.conversation_id == conversation_id)
                .order_by(ConversationRun.created_at.desc())
                .limit(1)
            )
            evidence["editing_paused_queue"] = before_save_runs.id == evidence["initial_run_id"]
        saved = _save_edit(api, conversation_id, second)
        second_run_id = _wait_promoted(evidence["second_id"])
        third = _enqueue(
            api,
            conversation_id,
            _payload(
                "作为发布前审查者，复查此前实现和测试，修正遗漏，并在 out/release_report.md 记录变更、验证证据和残余风险。",
                effort="low",
                permission="full_access",
            ),
        )
        evidence["third_id"] = third["id"]
        second_run, _ = api.wait_run(
            second_run_id, timeout=600, approval_handler=lambda _approval: "once"
        )
        third_run_id = _wait_promoted(evidence["third_id"])
        third_run, _ = api.wait_run(
            third_run_id, timeout=600, approval_handler=lambda _approval: "once"
        )
        initial_events = api.json("GET", f"/runs/{evidence['initial_run_id']}/events")
        with SessionLocal() as session:
            queue_items = list(
                session.scalars(
                    select(ConversationFollowUp)
                    .where(ConversationFollowUp.conversation_id == conversation_id)
                    .order_by(ConversationFollowUp.queue_position)
                )
            )
            runs = list(
                session.scalars(
                    select(ConversationRun)
                    .where(ConversationRun.conversation_id == conversation_id)
                    .order_by(ConversationRun.created_at)
                )
            )
            shell_tasks = list(
                session.scalars(
                    select(RuntimeTask).where(RuntimeTask.run_id == evidence["initial_run_id"])
                )
            )
            shell_task = max(
                (task for task in shell_tasks if task.kind == "shell_join"),
                key=lambda task: int(
                    json.loads(task.result_json or "{}").get("elapsed_ms") or 0
                ),
                default=None,
            )
            tool_executions = list(
                session.scalars(
                    select(ToolExecution).where(
                        ToolExecution.run_id == evidence["initial_run_id"]
                    )
                )
            )
            concurrent_work = bool(
                shell_task
                and shell_task.started_at
                and shell_task.finished_at
                and any(
                    tool.tool_name in {"read_file", "search_code", "edit_file"}
                    and shell_task.started_at <= tool.created_at <= shell_task.finished_at
                    for tool in tool_executions
                )
            )
            saved_attachments = session.scalar(
                select(FollowUpAttachment)
                .where(FollowUpAttachment.followup_id == evidence["second_id"])
                .order_by(FollowUpAttachment.ordinal.desc())
                .limit(1)
            )
            profile_ids = {run.model_profile_id for run in runs}
            prefix_hashes = list(
                session.scalars(
                    select(ModelCallUsage.prefix_hash)
                    .where(
                        ModelCallUsage.run_id == evidence["initial_run_id"],
                        ModelCallUsage.purpose == "tool_decision",
                    )
                    .order_by(ModelCallUsage.call_index)
                )
            )
            evidence.update(
                {
                    "saved_attachment_count": len(saved["attachments"]),
                    "new_attachment_name": saved_attachments.display_name,
                    "run_ids": [run.id for run in runs],
                    "run_statuses": [run.status for run in runs],
                    "one_model_profile": len(profile_ids) == 1,
                    "second_config": [second_run["thinking_effort"], second_run["permission_mode"]],
                    "third_config": [third_run["thinking_effort"], third_run["permission_mode"]],
                    "sequential_promotions": [item.promoted_run_id for item in queue_items if item.mode == "queue"],
                    "shell_task_succeeded": bool(shell_task and shell_task.status == "succeeded"),
                    "shell_task_notified": bool(
                        shell_task
                        and shell_task.notification_run_id == evidence["initial_run_id"]
                        and shell_task.notification_consumed_at
                    ),
                    "task_delivery_event": any(
                        event["event_type"] == "runtime_task_delivered"
                        for event in initial_events
                    ),
                    "task_status_calls": sum(
                        tool.tool_name == "task_status" for tool in tool_executions
                    ),
                    "worked_while_shell_running": concurrent_work,
                    "prefix_hash_count": len(prefix_hashes),
                    "prefix_hash_stable": bool(prefix_hashes) and len(set(prefix_hashes)) == 1,
                    "guidance_applied": any(
                        event["event_type"] == "guidance_applied" for event in initial_events
                    ),
                }
            )
    except Exception as error:
        evidence["completion_error"] = f"{type(error).__name__}: {error}"
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
