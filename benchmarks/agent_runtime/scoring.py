from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Iterable


def finished_tools(events: list[dict]) -> list[dict]:
    return [
        event["tool"]
        for event in events
        if event.get("event_type") == "tool_finished" and event.get("tool")
    ]


def tool_names(events: list[dict]) -> list[str]:
    return [tool["tool_name"] for tool in finished_tools(events)]


def error_codes(events: list[dict]) -> list[str]:
    return [
        tool["error_code"]
        for tool in finished_tools(events)
        if tool.get("error_code")
    ]


def tool_text(tool: dict) -> str:
    fields = [*(tool.get("parameters") or []), *(tool.get("results") or [])]
    return " ".join(
        str(value)
        for field in fields
        for value in (
            field.get("label", ""),
            field.get("value", ""),
        )
    )


def case_result(checks: dict[str, bool], **evidence) -> dict:
    return {"passed": all(checks.values()), "checks": checks, **evidence}


def validate_locator(run: dict, events: list[dict]) -> dict:
    names = tool_names(events)
    return case_result(
        {
            "run_succeeded": run["status"] == "succeeded",
            "used_search_code": "search_code" in names,
            "no_web_or_shell": not {"web_search", "web_fetch", "shell"} & set(names),
            "no_tool_errors": not error_codes(events),
        },
        tool_names=names,
        error_codes=error_codes(events),
    )


def validate_web(run: dict, events: list[dict]) -> dict:
    tools = finished_tools(events)
    names = [tool["tool_name"] for tool in tools]
    searches = [tool_text(tool).casefold() for tool in tools if tool["tool_name"] == "web_search"]
    placeholder = any(
        re.search(r"\b(?:test|example)\b|测试|例子", search) for search in searches
    )
    return case_result(
        {
            "run_succeeded": run["status"] == "succeeded",
            "used_web_search": bool(searches),
            "precise_query": not placeholder,
            "no_shell_fallback": "shell" not in names,
            "no_tool_errors": not error_codes(events),
        },
        tool_names=names,
        queries=searches,
        error_codes=error_codes(events),
    )


def validate_parallel_edit(
    workspace: Path,
    run: dict,
    events: list[dict],
    changes: dict,
) -> dict:
    started = [
        event
        for event in events
        if event.get("event_type") == "tool_started"
        and (event.get("tool") or {}).get("tool_name") == "edit_file"
    ]
    first_finished = next(
        (
            index
            for index, event in enumerate(events)
            if event.get("event_type") == "tool_finished"
            and (event.get("tool") or {}).get("tool_name") == "edit_file"
        ),
        -1,
    )
    paths = sorted(change["path"] for change in changes["changes"])
    concurrent = len(started) >= 2 and all(events.index(item) < first_finished for item in started[:2])
    return case_result(
        {
            "run_succeeded": run["status"] == "succeeded",
            "edits_started_as_batch": concurrent,
            "alpha_updated": (workspace / "alpha.txt").read_text(encoding="utf-8").strip()
            == "alpha=ready",
            "beta_updated": (workspace / "beta.txt").read_text(encoding="utf-8").strip()
            == "beta=ready",
            "audit_paths_exact": paths == ["alpha.txt", "beta.txt"],
            "audit_tools_exact": all(
                change["tool_name"] == "edit_file" for change in changes["changes"]
            ),
            "no_tool_errors": not error_codes(events),
        },
        tool_names=tool_names(events),
        audited_paths=paths,
    )


def validate_stale(workspace: Path, run: dict, events: list[dict]) -> dict:
    content = (workspace / "stale.txt").read_text(encoding="utf-8")
    codes = error_codes(events)
    return case_result(
        {
            "run_succeeded": run["status"] == "succeeded",
            "one_resource_change": codes == ["RESOURCE_CHANGED"],
            "target_applied": "mode=stable" in content,
            "external_field_preserved": "revision=2" in content,
            "no_shell_or_web": not {"shell", "web_search", "web_fetch"}
            & set(tool_names(events)),
        },
        tool_names=tool_names(events),
        error_codes=codes,
        final_content=content,
    )


def validate_cross_session(workspace: Path, cases: Iterable[tuple[dict, list[dict]]]) -> dict:
    cases = list(cases)
    codes = [code for _, events in cases for code in error_codes(events)]
    content = (workspace / "shared.txt").read_text(encoding="utf-8")
    return case_result(
        {
            "runs_succeeded": all(run["status"] == "succeeded" for run, _ in cases),
            "detected_conflict": "RESOURCE_CHANGED" in codes,
            "bounded_conflicts": codes.count("RESOURCE_CHANGED") == 1,
            "preserved_recovery": "result=" in content,
            "no_unrelated_tools": all(
                not {"shell", "web_search", "web_fetch"} & set(tool_names(events))
                for _, events in cases
            ),
        },
        error_codes=codes,
        final_content=content,
    )


def validate_shell_reads(
    cases: list[tuple[dict, list[dict]]],
    supervisor_peak: int,
    fifth_queued: bool,
    shell_version: str,
) -> dict:
    shell_tools = [
        tool
        for _, events in cases
        for tool in finished_tools(events)
        if tool["tool_name"] == "shell"
    ]
    starts = sorted(
        datetime.fromisoformat(event["created_at"])
        for _, events in cases[:4]
        for event in events
        if event.get("event_type") == "tool_started"
        and (event.get("tool") or {}).get("tool_name") == "shell"
    )
    finishes = sorted(
        datetime.fromisoformat(event["created_at"])
        for _, events in cases[:4]
        for event in events
        if event.get("event_type") == "tool_finished"
        and (event.get("tool") or {}).get("tool_name") == "shell"
    )
    version_seen = all(shell_version in tool_text(tool) for tool in shell_tools)
    return case_result(
        {
            "all_runs_succeeded": all(run["status"] == "succeeded" for run, _ in cases),
            "supervisor_peak_four": supervisor_peak == 4,
            "fifth_observed_queued": fifth_queued,
            "four_shell_reads_overlap": len(starts) >= 4
            and bool(finishes)
            and max(starts[:4]) < min(finishes),
            "five_shell_calls": len(shell_tools) == 5,
            "powershell_version_exact": shell_version == "7.6.3" and version_seen,
            "no_tool_errors": all(not error_codes(events) for _, events in cases),
        },
        supervisor_peak=supervisor_peak,
        fifth_queued=fifth_queued,
        shell_version=shell_version,
        elapsed_ms=[tool["elapsed_ms"] for tool in shell_tools],
    )


def validate_shell_writes(
    workspace: Path,
    cases: list[tuple[dict, list[dict]]],
) -> dict:
    tools = [
        tool
        for _, events in cases
        for tool in finished_tools(events)
        if tool["tool_name"] == "shell"
    ]
    elapsed = sorted(tool["elapsed_ms"] for tool in tools)
    content = (workspace / "write.log").read_text(encoding="utf-8")
    return case_result(
        {
            "runs_succeeded": all(run["status"] == "succeeded" for run, _ in cases),
            "two_writes": len(tools) == 2,
            "writer_waited_for_lock": len(elapsed) == 2 and elapsed[-1] >= 3_500,
            "both_results_present": "writer-1" in content and "writer-2" in content,
            "no_tool_errors": all(not error_codes(events) for _, events in cases),
        },
        elapsed_ms=elapsed,
        final_content=content,
    )
