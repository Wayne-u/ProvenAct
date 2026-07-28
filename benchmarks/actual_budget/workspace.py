from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, MutableMapping

from .spec import (
    MAX_AGENTS_BYTES,
    REPOSITORY_SHA,
    REPOSITORY_TAG,
    REPOSITORY_URL,
    SUITES,
    SuiteSpec,
    compose_agents,
    manifest_json,
)


RunCommand = Callable[[list[str], Path | None], subprocess.CompletedProcess[str]]


def _remove_readonly(function, path: str, _error) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def platform_command(command: list[str], platform: str = os.name) -> list[str]:
    if platform == "nt" and command and command[0] in {"corepack", "npx"}:
        return [command[0] + ".cmd", *command[1:]]
    return command


def run_command(
    command: list[str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        platform_command(command),
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )


def require_success(result: subprocess.CompletedProcess[str], label: str) -> str:
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{label}失败：{detail[:4_000]}")
    return result.stdout.strip()


def configure_dependency_environment(
    root: Path,
    environment: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    benchmark_base = root.resolve().parent
    if (
        benchmark_base.name != "actual-budget"
        or benchmark_base.parent.name != "benchmarks"
    ):
        raise RuntimeError(f"拒绝在 benchmark 根目录之外配置依赖缓存：{root}")
    cache = benchmark_base / "_cache"
    paths = {
        "COREPACK_HOME": cache / "corepack",
        "YARN_GLOBAL_FOLDER": cache / "yarn",
        "npm_config_cache": cache / "npm",
        "PLAYWRIGHT_BROWSERS_PATH": cache / "playwright",
        "TEMP": cache / "temp",
        "TMP": cache / "temp",
        "XDG_CACHE_HOME": cache / "xdg",
    }
    for path in set(paths.values()):
        path.mkdir(parents=True, exist_ok=True)
    values = {key: str(path) for key, path in paths.items()}
    values.update(
        {
            "YARN_ENABLE_GLOBAL_CACHE": "true",
            "YARN_NM_MODE": "hardlinks-global",
        }
    )
    target = os.environ if environment is None else environment
    target.update(values)
    return values


@dataclass(frozen=True)
class PreparedWorkspace:
    suite: str
    root: Path
    fixture_head: str
    agents_sha256: str
    agents_bytes: int


class ActualBudgetWorkspace:
    def __init__(
        self,
        root: Path,
        *,
        runner: RunCommand = run_command,
    ) -> None:
        self.root = root.resolve()
        self.source = self.root / "source.git"
        self.worktrees = self.root / "worktrees"
        self.runtime = self.root / "runtime"
        self.evidence = self.root / "evidence"
        self.artifacts = self.root / "artifacts"
        self.state_path = self.root / "workspace.json"
        self._run = runner

    def prepare(self) -> dict:
        if self.root.exists():
            raise RuntimeError(f"benchmark 目录已存在：{self.root}")
        for path in (
            self.root,
            self.worktrees,
            self.runtime,
            self.evidence,
            self.artifacts,
        ):
            path.mkdir()
        self._prepare_source()
        prepared = [self._prepare_suite(spec) for spec in SUITES.values()]
        state = {
            "repository": {
                "url": REPOSITORY_URL,
                "tag": REPOSITORY_TAG,
                "sha": REPOSITORY_SHA,
            },
            "source": str(self.source),
            "workspaces": {
                item.suite: {
                    "root": str(item.root),
                    "fixture_head": item.fixture_head,
                    "agents_sha256": item.agents_sha256,
                    "agents_bytes": item.agents_bytes,
                }
                for item in prepared
            },
        }
        self.state_path.write_text(manifest_json(state), encoding="utf-8", newline="\n")
        return state

    def load(self) -> dict:
        if not self.state_path.is_file():
            raise RuntimeError(f"benchmark 工作区尚未 prepare：{self.root}")
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def validate_prepared(self) -> dict:
        state = self.load()
        if state.get("repository") != {
            "url": REPOSITORY_URL,
            "tag": REPOSITORY_TAG,
            "sha": REPOSITORY_SHA,
        }:
            raise RuntimeError("benchmark 工作区仓库快照不匹配")
        if Path(state.get("source", "")).resolve() != self.source:
            raise RuntimeError("benchmark source 路径不匹配")
        workspaces = state.get("workspaces") or {}
        if set(workspaces) != set(SUITES):
            raise RuntimeError("benchmark worktree 清单不完整")
        for key, spec in SUITES.items():
            item = workspaces[key]
            workspace = Path(item.get("root", "")).resolve()
            if workspace != (self.worktrees / spec.workspace_name).resolve():
                raise RuntimeError(f"{key} worktree 路径不匹配")
            head = require_success(
                self._run(["git", "rev-parse", "HEAD"], workspace),
                f"读取 {key} fixture commit",
            )
            if head != item.get("fixture_head"):
                raise RuntimeError(f"{key} fixture commit 已变化")
            agents = (workspace / "AGENTS.md").read_bytes()
            if (
                hashlib.sha256(agents).hexdigest() != item.get("agents_sha256")
                or len(agents) != item.get("agents_bytes")
            ):
                raise RuntimeError(f"{key} AGENTS.md 快照已变化")
        return state

    def install_dependencies(self, suite_keys: tuple[str, ...]) -> dict:
        if not suite_keys or not set(suite_keys).issubset(SUITES):
            raise ValueError("依赖安装必须指定有效 Suite")
        state = self.load()
        workspaces = state["workspaces"]
        dependencies = state.setdefault(
            "dependencies",
            {"yarn": "", "playwright": "", "suites": {}},
        )
        for key in dict.fromkeys(suite_keys):
            item = workspaces[key]
            workspace = Path(item["root"])
            if dependencies["suites"].get(key) and (workspace / "node_modules").is_dir():
                continue
            yarn = require_success(
                self._run(["corepack", "yarn", "--version"], workspace),
                "检查 Actual Budget Yarn",
            )
            if yarn != "4.13.0":
                raise RuntimeError(f"Actual Budget Yarn 版本漂移：{yarn}")
            before = require_success(
                self._run(["git", "status", "--porcelain"], workspace),
                f"检查 {key} 安装前状态",
            )
            require_success(
                self._run(
                    ["corepack", "yarn", "install", "--immutable"],
                    workspace,
                ),
                f"安装 {key} 依赖",
            )
            self._remove_local_yarn_archives(workspace)
            after = require_success(
                self._run(["git", "status", "--porcelain"], workspace),
                f"检查 {key} 安装后状态",
            )
            if after != before:
                raise RuntimeError(f"{key} 安装依赖改变了 tracked 状态")
            dependencies["yarn"] = yarn
            dependencies["suites"][key] = True
            self.state_path.write_text(
                manifest_json(state),
                encoding="utf-8",
                newline="\n",
            )
        self.state_path.write_text(
            manifest_json(state),
            encoding="utf-8",
            newline="\n",
        )
        return dependencies

    def install_browser(self) -> str:
        state = self.load()
        dependencies = state.setdefault(
            "dependencies",
            {"yarn": "", "playwright": "", "suites": {}},
        )
        if dependencies["playwright"]:
            return dependencies["playwright"]
        main = Path(state["workspaces"]["main"]["root"])
        if not dependencies["suites"].get("main") or not (
            main / "node_modules"
        ).is_dir():
            raise RuntimeError("安装 Chromium 前必须先完成 main 依赖")
        version = require_success(
            self._run(
                [
                    "corepack",
                    "yarn",
                    "workspace",
                    "@actual-app/web",
                    "run",
                    "playwright",
                    "--version",
                ],
                main,
            ),
            "检查 Actual Budget Playwright",
        )
        require_success(
            self._run(
                [
                    "corepack",
                    "yarn",
                    "workspace",
                    "@actual-app/web",
                    "run",
                    "playwright",
                    "install",
                    "chromium",
                ],
                main,
            ),
            "安装 Actual Budget Chromium",
        )
        dependencies["playwright"] = version
        self.state_path.write_text(
            manifest_json(state),
            encoding="utf-8",
            newline="\n",
        )
        return version

    @staticmethod
    def _remove_local_yarn_archives(workspace: Path) -> None:
        cache = workspace / ".yarn" / "cache"
        if not cache.is_dir():
            return
        for path in cache.iterdir():
            if path.is_file() and (
                path.suffix.casefold() == ".zip" or ".zip-" in path.name.casefold()
            ):
                path.unlink()

    def cleanup(self) -> None:
        expected = self.root.parent.resolve()
        if self.root.name in {"", ".", ".."}:
            raise RuntimeError("拒绝删除未验证的 benchmark 路径")
        if expected.name != "actual-budget" or expected.parent.name != "benchmarks":
            raise RuntimeError(f"拒绝删除 benchmark 根目录之外的路径：{self.root}")
        if self.root.is_dir():
            shutil.rmtree(self.root, onexc=_remove_readonly)

    def _prepare_source(self) -> None:
        require_success(
            self._run(["git", "init", "--bare", str(self.source)], None),
            "创建 bare clone",
        )
        require_success(
            self._run(
                [
                    "git",
                    "--git-dir",
                    str(self.source),
                    "config",
                    "core.longpaths",
                    "true",
                ],
                None,
            ),
            "启用 Actual Budget 长路径 checkout",
        )
        require_success(
            self._run(
                ["git", "--git-dir", str(self.source), "remote", "add", "origin", REPOSITORY_URL],
                None,
            ),
            "配置 Actual Budget origin",
        )
        require_success(
            self._run(
                [
                    "git",
                    "--git-dir",
                    str(self.source),
                    "fetch",
                    "--depth=1",
                    "origin",
                    REPOSITORY_SHA,
                ],
                None,
            ),
            "获取固定 Actual Budget commit",
        )
        fetched = require_success(
            self._run(
                ["git", "--git-dir", str(self.source), "rev-parse", "FETCH_HEAD"],
                None,
            ),
            "解析 Actual Budget commit",
        )
        if fetched != REPOSITORY_SHA:
            raise RuntimeError(f"Actual Budget commit 漂移：{fetched}")
        require_success(
            self._run(
                [
                    "git",
                    "--git-dir",
                    str(self.source),
                    "update-ref",
                    "refs/benchmark/base",
                    REPOSITORY_SHA,
                ],
                None,
            ),
            "固定 benchmark ref",
        )
        require_success(
            self._run(
                [
                    "git",
                    "--git-dir",
                    str(self.source),
                    "remote",
                    "set-url",
                    "--push",
                    "origin",
                    "disabled://actual-budget-benchmark",
                ],
                None,
            ),
            "禁用上游 push",
        )

    def _prepare_suite(self, suite: SuiteSpec) -> PreparedWorkspace:
        workspace = self.worktrees / suite.workspace_name
        require_success(
            self._run(
                [
                    "git",
                    "--git-dir",
                    str(self.source),
                    "worktree",
                    "add",
                    "--detach",
                    str(workspace),
                    "refs/benchmark/base",
                ],
                None,
            ),
            f"创建 {suite.key} worktree",
        )
        upstream = (workspace / "AGENTS.md").read_text(encoding="utf-8")
        combined = compose_agents(upstream, suite)
        content = combined.encode("utf-8")
        if len(content) > MAX_AGENTS_BYTES:
            raise RuntimeError(f"{suite.key} AGENTS.md 超过大小限制")
        (workspace / "AGENTS.md").write_text(
            combined,
            encoding="utf-8",
            newline="\n",
        )
        require_success(self._run(["git", "add", "AGENTS.md"], workspace), "暂存 AGENTS")
        require_success(
            self._run(
                [
                    "git",
                    "-c",
                    "user.name=LocalRAG Benchmark",
                    "-c",
                    "user.email=benchmark@example.invalid",
                    "commit",
                    "--no-verify",
                    "-m",
                    f"chore: add {suite.key} delivery contract",
                ],
                workspace,
            ),
            f"提交 {suite.key} fixture",
        )
        fixture_head = require_success(
            self._run(["git", "rev-parse", "HEAD"], workspace),
            f"读取 {suite.key} fixture commit",
        )
        return PreparedWorkspace(
            suite.key,
            workspace,
            fixture_head,
            hashlib.sha256(content).hexdigest(),
            len(content),
        )
