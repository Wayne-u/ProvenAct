from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmarks.agent_runtime.runner import AgentRuntimeBenchmark  # noqa: E402
from benchmarks.agent_runtime.spec import new_run_id, run_root  # noqa: E402
from benchmarks.agent_runtime.workspace import prepare_workspace  # noqa: E402


def execute(base_path: str | None = None) -> Path:
    run_id = new_run_id()
    root = run_root(run_id, base_path)
    root.mkdir(parents=True)
    workspace = prepare_workspace(root, Path(__file__).parent / "fixtures")
    benchmark = AgentRuntimeBenchmark(root, ROOT, workspace)
    report = benchmark.execute()
    return benchmark.write_outputs(report)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--benchmark-base")
    args = parser.parse_args()
    report_path = execute(args.benchmark_base)
    print(report_path)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
