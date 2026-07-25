from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from typing import Any


BODY_MARKER = "REVIEW_BODY_MARKER"
CATALOG_MARKER = "以下是本次运行已启用 Skill 的权威目录"
ACTIVE_MARKER = "当前运行已激活 Skill `review`"
_ids = count(1)


def _message_text(messages: list[dict[str, Any]]) -> str:
    return "\n".join(
        content
        for message in messages
        if isinstance((content := message.get("content")), str)
    )


def _tool_names(payload: dict[str, Any]) -> set[str]:
    return {
        str((tool.get("function") or {}).get("name") or "")
        for tool in payload.get("tools") or []
    }


def _completion(
    payload: dict[str, Any],
    *,
    content: str | None = None,
    tool_name: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sequence = next(_ids)
    message: dict[str, Any] = {"role": "assistant", "content": content}
    finish_reason = "stop"
    if tool_name:
        message["tool_calls"] = [
            {
                "id": f"call_{sequence}",
                "type": "function",
                "function": {
                    "name": tool_name,
                    "arguments": json.dumps(arguments or {}, ensure_ascii=False),
                },
            }
        ]
        finish_reason = "tool_calls"
    prompt_tokens = max(1, len(json.dumps(payload, ensure_ascii=False)) // 4)
    return {
        "id": f"chatcmpl-{sequence}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": payload.get("model") or "skill-e2e",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": 20,
            "total_tokens": prompt_tokens + 20,
        },
    }


def _memory_response(payload: dict[str, Any]) -> dict[str, Any]:
    user = next(
        message.get("content", "{}")
        for message in reversed(payload.get("messages") or [])
        if message.get("role") == "user"
    )
    source = json.loads(user)
    skills = []
    final_answer = str(source.get("final_answer") or "")
    if "SKILL_E2E_OK" in final_answer:
        skills = [
            {
                "name": "review",
                "version": "1",
                "sha256": "0" * 64,
                "invocation": "model",
            }
        ]
    return _completion(
        payload,
        tool_name="commit_session_memory",
        arguments={
            "version": 1,
            "current_objective": str(source.get("current_user_goal") or "Skill E2E"),
            "constraints": [],
            "decisions": [],
            "completed": ["Skill 渐进式披露验收完成"],
            "changed_files": [],
            "verification": ["确定性模型验证目录、正文和工具权限状态"],
            "errors_and_corrections": [],
            "open_issues": [],
            "next_actions": [],
            "artifact_execution_ids": [],
            "skills_used": skills,
            "source_group_seq": int(source.get("required_source_group_seq") or 0),
        },
    )


def build_response(payload: dict[str, Any]) -> dict[str, Any]:
    messages = payload.get("messages") or []
    text = _message_text(messages)
    tools = _tool_names(payload)
    if "Coding Agent 的隔离 Session Memory 更新器" in text:
        return _memory_response(payload)
    if ACTIVE_MARKER in text:
        if BODY_MARKER not in text:
            raise ValueError("活动 Skill 请求缺少正文")
        if CATALOG_MARKER in text:
            raise ValueError("活动 Skill 请求仍携带目录")
        if "invoke_skill" in tools:
            raise ValueError("活动 Skill 请求仍暴露 invoke_skill")
        if tools != {"read_file"}:
            raise ValueError(f"活动 Skill 工具权限不正确：{sorted(tools)}")
        time.sleep(1.2)
        return _completion(payload, content="SKILL_E2E_OK")
    if "AUTO_SKILL_E2E" in text:
        if CATALOG_MARKER not in text:
            raise ValueError("自动调用首次请求缺少 Skill 目录")
        if BODY_MARKER in text:
            raise ValueError("自动调用首次请求提前注入 Skill 正文")
        if "invoke_skill" not in tools:
            raise ValueError("自动调用首次请求缺少 invoke_skill")
        return _completion(
            payload,
            tool_name="invoke_skill",
            arguments={"skill": "review", "args": "backend"},
        )
    raise ValueError("确定性 Skill 模型收到未识别请求")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        self._json(200, {"status": "ok"})

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length))
            response = build_response(payload)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            self._json(400, {"error": {"message": str(exc), "type": "skill_e2e_error"}})
            return
        self._json(200, response)

    def log_message(self, format: str, *args: object) -> None:
        return

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
