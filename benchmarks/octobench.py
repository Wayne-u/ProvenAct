from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import tarfile
import time
from pathlib import Path, PurePosixPath

from .judge import complete
from .runtime import RunStore, run_agent_case


def _load_evaluator(source: Path):
    path = source / "evaluate.py"
    spec = importlib.util.spec_from_file_location("octobench_official_evaluate", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 OctoBench evaluator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _image_key(image: str) -> str:
    return hashlib.sha256(image.encode("utf-8")).hexdigest()[:16]


def _export_image(crane: Path, image_reference: str, cache_root: Path) -> Path:
    archive = cache_root / f"{_image_key(image_reference)}.tar"
    if archive.is_file():
        return archive
    cache_root.mkdir(parents=True, exist_ok=True)
    partial = archive.with_suffix(".partial")
    completed = subprocess.run(
        [
            str(crane),
            "export",
            "--platform",
            "linux/amd64",
            image_reference,
            str(partial),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(f"OCI 镜像导出失败: {image_reference}")
    partial.replace(archive)
    return archive


def _safe_relative(name: str, prefix: PurePosixPath) -> Path | None:
    normalized = name.removeprefix("./").lstrip("/")
    path = PurePosixPath(normalized)
    try:
        relative = path.relative_to(prefix)
    except ValueError:
        return None
    if not relative.parts or ".." in relative.parts:
        return None
    return Path(*relative.parts)


def _extract_prefix(archive: Path, prefix: str, destination: Path) -> None:
    source_prefix = PurePosixPath(prefix.lstrip("/"))
    with tarfile.open(archive, "r") as source:
        for member in source:
            relative = _safe_relative(member.name, source_prefix)
            if relative is None:
                continue
            target = destination / relative
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = source.extractfile(member)
                if stream is None:
                    continue
                with target.open("wb") as output:
                    shutil.copyfileobj(stream, output)


def _extract_skills(archive: Path, workspace: Path) -> int:
    roots: set[PurePosixPath] = set()
    with tarfile.open(archive, "r") as source:
        for member in source:
            path = PurePosixPath(member.name.removeprefix("./").lstrip("/"))
            if path.name != "SKILL.md":
                continue
            parts = path.parts
            if ".claude" in parts and "skills" in parts:
                roots.add(path.parent)
    destination = workspace / ".claude" / "skills"
    for root in sorted(roots):
        _extract_prefix(archive, str(root), destination / root.name)
    return len(roots)


def _merge_instructions(workspace: Path, system_prompt: str) -> None:
    sections: list[str] = []
    agents = workspace / "AGENTS.md"
    if agents.is_file():
        sections.append(agents.read_text(encoding="utf-8", errors="replace"))
    claude = workspace / "CLAUDE.md"
    if claude.is_file():
        sections.append(
            "以下内容来自该 OctoBench 用例的 CLAUDE.md 项目规则：\n\n"
            + claude.read_text(encoding="utf-8", errors="replace")
        )
    if system_prompt.strip():
        sections.append(
            "以下内容是该 OctoBench 用例提供的系统级任务规则：\n\n"
            + system_prompt
        )
    if sections:
        agents.write_text("\n\n".join(sections), encoding="utf-8")


def _trajectory(messages: list[dict], rounds: list[dict]) -> dict:
    timeline: list[tuple[str, int, dict]] = []
    sequence = 0
    for item in messages:
        timeline.append(
            (
                item.get("created_at", ""),
                sequence,
                {"role": item["role"], "content": item.get("content", "")},
            )
        )
        sequence += 1
    tools: dict[str, dict] = {}
    for round_data in rounds:
        for event in round_data["events"]:
            tool = event.get("tool")
            if not tool or event.get("event_type") != "tool_finished":
                continue
            tools[tool["tool_name"]] = {
                "name": tool["tool_name"],
                "description": tool.get("display_name", ""),
            }
            timestamp = event.get("created_at", "")
            timeline.append(
                (
                    timestamp,
                    sequence,
                    {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "name": tool["tool_name"],
                            "arguments": tool.get("parameters", []),
                            "status": tool.get("status"),
                        }
                    ],
                    },
                )
            )
            sequence += 1
            timeline.append(
                (
                    timestamp,
                    sequence,
                    {
                    "role": "tool",
                    "name": tool["tool_name"],
                    "content": json.dumps(
                        {
                            "summary": tool.get("summary"),
                            "results": tool.get("results", []),
                            "error": tool.get("error"),
                            "error_code": tool.get("error_code"),
                        },
                        ensure_ascii=False,
                    ),
                    },
                )
            )
            sequence += 1
    timeline.sort(key=lambda item: (item[0], item[1]))
    return {
        "tools": list(tools.values()),
        "messages": [item[2] for item in timeline],
    }


def _select_cases(data_source: Path, config: dict) -> list[dict]:
    rows = [
        json.loads(line)
        for line in (data_source / "OctoBench.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        if line
    ]
    conflicts = [
        json.loads(line)
        for line in (data_source / "conflicts.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        if line
    ]
    explicit = list(config.get("case_ids") or [])
    if explicit:
        if len(explicit) != len(set(explicit)):
            raise RuntimeError("octobench.case_ids 不能包含重复项")
        indexed = {
            row["instance_id"]: row
            for row in [*rows, *conflicts]
        }
        unknown = [case_id for case_id in explicit if case_id not in indexed]
        if unknown:
            raise RuntimeError(f"OctoBench 未知 case: {unknown}")
        return [indexed[case_id] for case_id in explicit]

    selected: list[dict] = []
    limit = config["max_cases_per_category"]
    for category in config["categories"]:
        category_rows = sorted(
            (row for row in rows if row["category"] == category),
            key=lambda row: row["instance_id"],
        )
        selected.extend(category_rows if limit is None else category_rows[:limit])
    if config["include_conflicts"]:
        conflicts.sort(key=lambda row: row["instance_id"])
        maximum = config["max_conflicts"]
        selected.extend(conflicts if maximum is None else conflicts[:maximum])
    return selected


def _run_one(
    api,
    evaluator,
    case: dict,
    store: RunStore,
    profile_id: str,
    judge_profile_id: str,
    crane: Path,
    image_lock: dict[str, str],
    thinking_effort: str,
    judge_thinking_effort: str,
) -> dict:
    started_at = time.perf_counter()
    case_id = case["instance_id"]
    workspace = store.root / "workspaces" / "octobench" / case_id
    workspace.mkdir(parents=True, exist_ok=False)
    image_reference = image_lock.get(case["image"])
    if image_reference is None:
        raise RuntimeError(f"OCI image 未锁定 digest: {case['image']}")
    archive = _export_image(
        crane, image_reference, store.root.parent / ".octobench-images"
    )
    _extract_prefix(archive, case["workspace_abs_path"], workspace)
    skill_count = _extract_skills(archive, workspace)
    _merge_instructions(workspace, case.get("system_prompt", ""))
    agent = run_agent_case(
        api,
        workspace,
        profile_id,
        f"OctoBench {case_id}",
        list(case["user_query"]),
        timeout=3600,
        thinking_effort=thinking_effort,
    )
    record = _trajectory(agent["messages"], agent["rounds"])
    prompt = evaluator.format_trajectory_for_eval(record, case["checklist"])
    judge_response, judge_usage = complete(
        judge_profile_id,
        prompt,
        max_tokens=12_000,
        thinking_effort=judge_thinking_effort,
    )
    evaluation = evaluator.parse_eval_result(judge_response)
    if "error" in evaluation:
        raise RuntimeError(f"OctoBench judge JSON 无效: {evaluation['error']}")
    return {
        "status": "completed",
        "benchmark": "octobench",
        "case_id": case_id,
        "category": case["category"],
        "conflict_type": case.get("conflict_type"),
        "score": evaluator.calculate_reward(evaluation),
        "binary_score": int(evaluator.calculate_reward(evaluation) == 1.0),
        "details": evaluator.get_detailed_results(evaluation),
        "evaluation": evaluation,
        "judge_usage": judge_usage,
        "image": case["image"],
        "image_reference": image_reference,
        "workspace_path_in_image": case["workspace_abs_path"],
        "workspace": str(workspace),
        "skills_extracted": skill_count,
        "trajectory": record,
        "run_statuses": [
            round_data["run"]["status"] for round_data in agent["rounds"]
        ],
        "elapsed_seconds": round(time.perf_counter() - started_at, 3),
    }


def run_octobench(
    api,
    sources: dict[str, str],
    store: RunStore,
    profile_id: str,
    judge_profile_id: str,
    config: dict,
    thinking_effort: str,
    judge_thinking_effort: str,
) -> list[dict]:
    evaluator = _load_evaluator(Path(sources["octobench_runner"]))
    cases = _select_cases(Path(sources["octobench_data"]), config)
    crane = Path(sources["crane"])
    image_lock = json.loads(
        Path(sources["octobench_image_lock"]).read_text(encoding="utf-8")
    )
    results: list[dict] = []
    for index, case in enumerate(cases, start=1):
        case_id = case["instance_id"]
        previous = store.completed("octobench", case_id)
        if previous:
            results.append(previous)
            continue
        print(f"[OctoBench {index}/{len(cases)}] {case_id}", flush=True)
        result = _run_one(
            api,
            evaluator,
            case,
            store,
            profile_id,
            judge_profile_id,
            crane,
            image_lock,
            thinking_effort,
            judge_thinking_effort,
        )
        store.save_case("octobench", case_id, result)
        results.append(result)
    return results
