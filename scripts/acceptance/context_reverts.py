from __future__ import annotations

from pathlib import Path
from typing import Any

from acceptance.context_environment import build_project
from acceptance.context_resume import conversation_head_run_id, unrecorded_head


FORK_PROMPT = (
    "继续。不要修改源码，重新读取关键文件并实际运行构建和测试，确认 Fork 可以继续项目。"
)
CODE_MUTATION_PROMPT = "继续。给一个源码文件增加注释 CODE_REVERT_ACCEPTANCE，并实际构建测试。"
CODE_REREAD_PROMPT = "继续。按上下文要求先重读受影响文件，不修改源码，再实际构建测试。"
CONTEXT_MUTATION_PROMPT = (
    "继续。给一个源码文件增加注释 CONTEXT_REVERT_ACCEPTANCE，并实际构建测试。"
)
CONTEXT_REREAD_PROMPT = (
    "继续。按上下文要求重读当前工作区受影响文件，不修改源码，再实际构建测试。"
)
BOTH_MUTATION_PROMPT = (
    "继续。先重读要求的文件，再增加注释 BOTH_REVERT_ACCEPTANCE，并实际构建测试。"
)
FINAL_PROMPT = "继续。重新读取关键文件并实际构建测试，确认 both revert 后可以继续。"


def _fork_record(host, api, record: dict, base: dict) -> dict:
    fork_record = next(
        (
            item
            for item in host.result["conversations"]
            if item["name"] == "fork-continuation"
        ),
        None,
    )
    if not fork_record:
        forked = api.json("POST", f"/runs/{base['run_id']}/fork")
        fork_record = {
            "name": "fork-continuation",
            "profile_id": record["profile_id"],
            "profile_name": record["profile_name"],
            "project_id": record["project_id"],
            "conversation_id": forked["conversation"]["id"],
            "workspace": record["workspace"],
            "turns": [],
        }
        host.result["conversations"].append(fork_record)
    if not fork_record.get("ignored_run_ids"):
        fork_record["ignored_run_ids"] = [
            conversation_head_run_id(fork_record["conversation_id"])
        ]
    fork_turn = (
        fork_record["turns"][0]
        if fork_record["turns"]
        else host._run_prompt(api, fork_record, FORK_PROMPT)
    )
    host.require(
        "shell" in {tool["name"] for tool in fork_turn["tools"]},
        "Fork 未实际构建测试",
    )
    return fork_record


def _turn(host, api, record: dict, state: dict, key: str, prompt: str) -> dict:
    if key in state:
        return state[key]
    start = int(state["start_turn"])
    existing = next(
        (turn for turn in reversed(record["turns"][start:]) if turn["prompt"] == prompt),
        None,
    )
    state[key] = existing or host._run_prompt(api, record, prompt)
    host.save()
    return state[key]


def _rollback(host, api, state: dict, key: str, run_id: str, mode: str) -> dict:
    if key not in state:
        state[key] = api.json(
            "POST", f"/runs/{run_id}/rollback", json={"mode": mode}
        )
        host.save()
    return state[key]


def run_fork_and_revert(host: Any, api: Any, record: dict, base: dict) -> None:
    fork_record = _fork_record(host, api, record, base)
    pending = unrecorded_head(record)
    host.save()
    if pending and pending[2] == "succeeded":
        record.setdefault("recovered_runs", []).append(
            {"run_id": pending[0], "status": pending[2], "prompt": pending[1]}
        )
        host.save()
    elif pending:
        host._run_prompt(api, record, pending[1])
    state = record.setdefault(
        "revert_acceptance",
        {"start_turn": len(record["turns"])},
    )
    _rollback(host, api, state, "baseline", base["run_id"], "both")

    mutation_a = _turn(
        host, api, record, state, "code_mutation", CODE_MUTATION_PROMPT
    )
    host.require(
        api.json("GET", f"/runs/{mutation_a['run_id']}/workspace-changes")[
            "source_change_count"
        ]
        > 0,
        "code revert 前没有源码变更",
    )
    code = _rollback(host, api, state, "code", base["run_id"], "code")
    host.require(code["workspace_reverted"], "code revert 未恢复工作区")
    _turn(host, api, record, state, "code_reread", CODE_REREAD_PROMPT)

    mutation_b = _turn(
        host, api, record, state, "context_mutation", CONTEXT_MUTATION_PROMPT
    )
    context = _rollback(host, api, state, "context", base["run_id"], "context")
    host.require(not context["workspace_reverted"], "context revert 不应恢复工作区")
    host.require(
        not context["context_workspace_consistent"], "context revert 未标记不一致"
    )
    _turn(host, api, record, state, "context_reread", CONTEXT_REREAD_PROMPT)
    if "workspace_revert" not in state:
        state["workspace_revert"] = api.json(
            "POST", f"/runs/{mutation_b['run_id']}/workspace-revert"
        )
        host.save()

    mutation_c = _turn(
        host, api, record, state, "both_mutation", BOTH_MUTATION_PROMPT
    )
    host.require(
        api.json("GET", f"/runs/{mutation_c['run_id']}/workspace-changes")[
            "source_change_count"
        ]
        > 0,
        "both revert 前没有源码变更",
    )
    if state.get("both") and not state["both"]["context_workspace_consistent"]:
        state.pop("both")
        host.save()
    both = _rollback(host, api, state, "both", base["run_id"], "both")
    host.require(both["workspace_reverted"], "both revert 未恢复工作区")
    host.require(
        both["context_workspace_consistent"], "both revert 后上下文与工作区不一致"
    )
    final_turn = _turn(host, api, record, state, "final_turn", FINAL_PROMPT)
    host.require(
        "shell" in {tool["name"] for tool in final_turn["tools"]},
        "both revert 后未实际构建测试",
    )
    if "final_build" not in state:
        state["final_build"] = build_project(
            Path(record["workspace"]), host.output, "after-reverts"
        )
        host.save()
    host.require(state["final_build"]["passed"], "Fork/Revert 后独立构建测试失败")
    record["fork_revert"] = {
        "fork_conversation_id": fork_record["conversation_id"],
        "code": code,
        "context": context,
        "both": both,
        "final_build": state["final_build"],
    }
    host.save()
