from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from .api import AcceptanceApi


def _remove_readonly(function, path: str, _error) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def preserve_run_artifacts(
    repository_root: Path,
    output_dir: Path,
    run_ids: list[str],
) -> None:
    destination = output_dir / "run-artifacts"
    for run_id in run_ids:
        source = repository_root / "data" / "artifacts" / "runs" / run_id
        if source.is_dir():
            shutil.copytree(source, destination / run_id)


def cleanup_acceptance_resources(
    api: AcceptanceApi,
    projects: list[dict],
    knowledge_bases: list[dict],
    workspace_root: Path,
) -> dict:
    errors = []
    for project in reversed(projects):
        try:
            conversations = api.json(
                "GET",
                "/conversations",
                params={"project_id": project["id"]},
            )
            for conversation in conversations:
                messages = api.json(
                    "GET",
                    f"/conversations/{conversation['id']}/messages",
                )
                active_ids = {
                    message["run_id"]
                    for message in messages
                    if message.get("run_id")
                    and message.get("run_status")
                    in {"queued", "running", "canceling", "awaiting_approval"}
                }
                for run_id in active_ids:
                    api.json("POST", f"/runs/{run_id}/cancel")
                    api.wait_run(run_id, timeout=120)
            api.json("POST", f"/projects/{project['id']}/archive")
            api.request("DELETE", f"/projects/{project['id']}")
        except Exception as exc:
            errors.append(f"project {project['id']}: {exc}")
    for knowledge_base in reversed(knowledge_bases):
        try:
            api.request("DELETE", f"/knowledge-bases/{knowledge_base['id']}")
        except Exception as exc:
            errors.append(f"knowledge base {knowledge_base['id']}: {exc}")
    if workspace_root.is_dir():
        try:
            shutil.rmtree(workspace_root, onexc=_remove_readonly)
        except OSError as exc:
            errors.append(f"workspace cleanup: {exc}")
    return {
        "temporary_workspace_removed": not workspace_root.exists(),
        "errors": errors,
    }
