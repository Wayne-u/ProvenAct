from __future__ import annotations

import argparse
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmarks.actual_budget.spec import (  # noqa: E402
    BENCHMARK_THINKING_EFFORT,
    MODEL_CONTEXT_WINDOW,
    MODEL_NAME,
    MODEL_PROVIDER,
    PROVIDER_500_RETRY_LIMIT,
    REPOSITORY_SHA,
    REPOSITORY_TAG,
    REPOSITORY_URL,
    SCHEMA_VERSION,
    SUITES,
    manifest_json,
    new_run_id,
    prompt_manifest,
    run_root,
    sha256_bytes,
)
from benchmarks.actual_budget.workspace import (  # noqa: E402
    ActualBudgetWorkspace,
    configure_dependency_environment,
    require_success,
    run_command,
)


def _version(command: list[str], label: str) -> str:
    return require_success(run_command(command), label).splitlines()[0]


def _skills() -> dict:
    from app.core.config import get_settings

    root = get_settings().user_skills_dir
    result = {}
    for spec in SUITES.values():
        skill = root / spec.skill / "SKILL.md"
        if not skill.is_file():
            raise RuntimeError(f"缺少用户级 Skill：{spec.skill}")
        content = skill.read_bytes()
        result[spec.skill] = {
            "source": str(skill),
            "sha256": sha256_bytes(content),
            "bytes": len(content),
        }
    return result


def _preflight() -> dict:
    remote = require_success(
        run_command(
            [
                "git",
                "ls-remote",
                REPOSITORY_URL,
                f"refs/tags/{REPOSITORY_TAG}",
            ]
        ),
        "解析 Actual Budget tag",
    )
    resolved = remote.split()[0] if remote else ""
    if resolved != REPOSITORY_SHA:
        raise RuntimeError(f"{REPOSITORY_TAG} 解析为 {resolved}，不是固定 SHA")
    node = _version(["node", "--version"], "检查 Node.js")
    major = int(node.removeprefix("v").split(".", 1)[0])
    if major < 22:
        raise RuntimeError(f"Node.js 版本不足：{node}")
    powershell = require_success(
        run_command(
            [
                "pwsh",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$PSVersionTable.PSVersion.ToString()",
            ]
        ),
        "检查 PowerShell",
    )
    return {
        "git": _version(["git", "--version"], "检查 Git"),
        "node": node,
        "npx": _version(["npx", "--version"], "检查 npx"),
        "powershell": powershell,
        "skills": _skills(),
    }


def _runtime_contract(settings: Any) -> dict:
    current = {
        "run_parallelism": settings.agent_run_parallelism,
        "tool_parallelism": settings.agent_tool_parallelism,
        "local_inference_parallelism": settings.local_inference_parallelism,
        "shell_process_parallelism": settings.shell_process_parallelism,
        "shell_detached_parallelism": settings.shell_detached_parallelism,
        "shell_foreground_yield_seconds": settings.shell_foreground_yield_seconds,
    }
    required = {
        "run_parallelism": 4,
        "tool_parallelism": 4,
        "local_inference_parallelism": 1,
        "shell_process_parallelism": 4,
        "shell_detached_parallelism": 3,
        "shell_foreground_yield_seconds": 25,
    }
    if current != required:
        raise RuntimeError(
            "Actual Budget benchmark 运行配置不匹配："
            + ", ".join(
                f"{key}={current[key]}（要求 {value}）"
                for key, value in required.items()
                if current[key] != value
            )
        )
    return {
        "max_tool_calls": settings.agent_tool_max_calls,
        "max_tool_rounds": settings.agent_tool_max_rounds,
        **current,
        "provider_500_retry_limit": PROVIDER_500_RETRY_LIMIT,
    }


def _new_manifest(run_id: str, preflight: dict) -> dict:
    from app.core.config import get_settings

    settings = get_settings()
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "repository": {
            "url": REPOSITORY_URL,
            "tag": REPOSITORY_TAG,
            "sha": REPOSITORY_SHA,
        },
        "model": {
            "provider": MODEL_PROVIDER,
            "model": MODEL_NAME,
            "context_window": MODEL_CONTEXT_WINDOW,
            "thinking_effort": BENCHMARK_THINKING_EFFORT,
        },
        "runtime": _runtime_contract(settings),
        "preflight": preflight,
        "suites": prompt_manifest(),
        "my_rag_head": require_success(
            run_command(["git", "rev-parse", "HEAD"], ROOT),
            "读取 my-rag HEAD",
        ),
        "status": "prepared",
    }


def prepare(run_id: str | None, benchmark_base: str | None = None) -> str:
    run_id = run_id or new_run_id(secrets.token_hex(4))
    root = run_root(run_id, base_path=benchmark_base)
    configure_dependency_environment(root)
    preflight = _preflight()
    workspace = ActualBudgetWorkspace(root)
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        raise RuntimeError(f"benchmark 已完成 prepare：{run_id}")
    workspace_state = (
        workspace.validate_prepared()
        if workspace.state_path.is_file()
        else workspace.prepare()
    )
    manifest = _new_manifest(run_id, preflight)
    manifest["workspace"] = workspace_state
    manifest["dependency_installation"] = "lazy_per_suite"
    (root / "manifest.json").write_text(
        manifest_json(manifest),
        encoding="utf-8",
        newline="\n",
    )
    print(run_id)
    return run_id


def cleanup(run_id: str, benchmark_base: str | None = None) -> None:
    root = run_root(run_id, base_path=benchmark_base)
    configure_dependency_environment(root)
    ActualBudgetWorkspace(root).cleanup()


def run_suites(
    run_id: str,
    suite: str,
    benchmark_base: str | None = None,
    *,
    max_new_turns: int | None = None,
) -> dict:
    from benchmarks.actual_budget.runtime import ActualBudgetRunController

    root = run_root(run_id, base_path=benchmark_base)
    configure_dependency_environment(root)
    workspace = ActualBudgetWorkspace(root)
    workspace.load()
    keys = list(SUITES) if suite == "all" else [suite]
    controller = ActualBudgetRunController(
        root,
        ROOT,
        max_new_turns=max_new_turns,
    )
    for key in keys:
        workspace.install_dependencies((key,))
        if key != "main":
            controller.run([key])
            continue
        with ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="actual-budget-browser",
        ) as executor:
            browser = executor.submit(workspace.install_browser)
            controller.before_default = lambda _spec: browser.result()
            controller.run([key])
        controller.before_default = None
    return controller.state


def resume(
    run_id: str,
    benchmark_base: str | None = None,
    *,
    suite: str = "all",
    max_new_turns: int | None = None,
) -> dict:
    return run_suites(
        run_id,
        suite,
        benchmark_base,
        max_new_turns=max_new_turns,
    )


def report(
    run_id: str,
    manual_scores: str | None = None,
    *,
    revalidate: bool = False,
    benchmark_base: str | None = None,
) -> dict:
    from benchmarks.actual_budget.report import generate_report

    root = run_root(run_id, base_path=benchmark_base)
    configure_dependency_environment(root)
    ActualBudgetWorkspace(root).load()
    return generate_report(
        root,
        ROOT,
        manual_scores=manual_scores,
        revalidate=revalidate,
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Actual Budget 设计长程 benchmark")
    sub = result.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--run-id")
    prepare_parser.add_argument("--benchmark-base")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--run-id", required=True)
    run_parser.add_argument("--suite", choices=(*SUITES, "all"), required=True)
    run_parser.add_argument("--benchmark-base")
    run_parser.add_argument("--max-new-turns", type=int)
    resume_parser = sub.add_parser("resume")
    resume_parser.add_argument("--run-id", required=True)
    resume_parser.add_argument("--benchmark-base")
    resume_parser.add_argument("--suite", choices=(*SUITES, "all"), default="all")
    resume_parser.add_argument("--max-new-turns", type=int)
    report_parser = sub.add_parser("report")
    report_parser.add_argument("--run-id", required=True)
    report_parser.add_argument("--manual-scores")
    report_parser.add_argument("--revalidate", action="store_true")
    report_parser.add_argument("--benchmark-base")
    cleanup_parser = sub.add_parser("cleanup")
    cleanup_parser.add_argument("--run-id", required=True)
    cleanup_parser.add_argument("--benchmark-base")
    all_parser = sub.add_parser("all")
    all_parser.add_argument("--benchmark-base")
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        if args.command == "prepare":
            prepare(args.run_id, args.benchmark_base)
        elif args.command == "cleanup":
            cleanup(args.run_id, args.benchmark_base)
        elif args.command == "run":
            run_suites(
                args.run_id,
                args.suite,
                args.benchmark_base,
                max_new_turns=args.max_new_turns,
            )
        elif args.command == "resume":
            resume(
                args.run_id,
                args.benchmark_base,
                suite=args.suite,
                max_new_turns=args.max_new_turns,
            )
        elif args.command == "report":
            report(
                args.run_id,
                args.manual_scores,
                revalidate=args.revalidate,
                benchmark_base=args.benchmark_base,
            )
        elif args.command == "all":
            run_id = prepare(None, args.benchmark_base)
            run_suites(run_id, "all", args.benchmark_base)
            report(run_id, benchmark_base=args.benchmark_base)
        else:
            raise RuntimeError(f"未知命令：{args.command}")
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
