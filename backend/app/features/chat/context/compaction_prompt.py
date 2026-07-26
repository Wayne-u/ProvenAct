from __future__ import annotations

import json

from pydantic import ValidationError

from app.ingestion.chunking import token_count

from .compaction_commit import CompactionTurn, ContextCompactionError
from .models import ContextFact, ContextGeneration
from .state import CompactionDraft, CompactionOutput


def compaction_messages_from_dialogue(
    generation: ContextGeneration,
    dialogue: list[dict],
    facts: list[ContextFact],
    latest_handoff: dict[str, str] | None,
) -> list[dict[str, str]]:
    payload = {
        "existing_state": json.loads(generation.current_state_json),
        "existing_rollup": json.loads(generation.rollup_json),
        "existing_facts": [
            {
                "kind": fact.kind,
                "text": fact.text,
                "rationale": fact.rationale,
                "source_message_id": fact.source_message_id,
            }
            for fact in facts
        ],
        "latest_handoff": latest_handoff,
        "dialogue": dialogue,
    }
    return [
        {
            "role": "system",
            "content": (
                "把给定旧对话压缩后，必须且只能调用一次 commit_context，"
                "并把完整结果作为 payload_json 字符串参数。"
                "current_state 必须完整反映当前目标、约束、"
                "偏好、决策、进度、验证、活跃文件、下一动作和不确定项；rollup 必须同时"
                "覆盖 existing_rollup 与本次 dialogue。只记录有消息证据的信息，source_message_ids "
                "必须来自输入。facts 以 existing_facts 为基础，只保留后续执行仍有价值的不可变事实。"
                "current_state 内容字段使用纯字符串；来源只写入 rollup 和 facts。"
                "不要输出正文、Markdown 或额外字段。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def compaction_messages(
    generation: ContextGeneration,
    eligible: list[CompactionTurn],
    facts: list[ContextFact],
    latest_handoff: dict[str, str] | None,
) -> list[dict[str, str]]:
    return compaction_messages_from_dialogue(
        generation,
        [
            {
                "run_id": turn.run_id,
                "user_message_id": turn.user.id,
                "assistant_message_id": turn.assistant.id,
                "messages": turn.messages,
            }
            for turn in eligible
        ],
        facts,
        latest_handoff,
    )


def compaction_tool() -> dict:
    schema = json.dumps(
        CompactionDraft.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return {
        "type": "function",
        "function": {
            "name": "commit_context",
            "description": "提交唯一的分代上下文压缩结果",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "payload_json": {
                        "type": "string",
                        "description": f"必须严格匹配此 JSON Schema：{schema}",
                    }
                },
                "required": ["payload_json"],
            },
        },
    }


def parse_compaction_decision(decision: dict) -> CompactionOutput:
    calls = decision.get("tool_calls") or []
    if len(calls) != 1:
        raise ContextCompactionError("模型未返回唯一的上下文压缩调用")
    function = calls[0].get("function") or {}
    if function.get("name") != "commit_context":
        raise ContextCompactionError("模型返回了无效的上下文压缩工具")
    raw = function.get("arguments")
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(arguments, dict) or set(arguments) != {"payload_json"}:
            raise ValueError("commit_context 参数无效")
        output = CompactionDraft.model_validate_json(arguments["payload_json"]).to_output()
        recent_files = {
            *(item.text for item in output.current_state.active_files),
            *output.rollup.active_files,
        }
        if len(recent_files) > 5:
            raise ContextCompactionError("上下文压缩的活跃文件超过 5 个")
        if token_count(json.dumps(sorted(recent_files), ensure_ascii=False)) > 4_000:
            raise ContextCompactionError("上下文压缩的活跃文件超过 4000 tokens")
        return output
    except ValidationError as exc:
        issues = ", ".join(
            f"{'.'.join(map(str, item['loc']))}:{item['type']}"
            for item in exc.errors(include_url=False, include_input=False)[:5]
        )
        raise ContextCompactionError(f"上下文压缩 Schema 无效：{issues}") from exc
    except (TypeError, ValueError) as exc:
        raise ContextCompactionError("上下文压缩 payload_json 不是合法 JSON") from exc
