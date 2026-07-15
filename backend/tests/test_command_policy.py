from pathlib import Path

from app.features.tools.command_execution import execute_command_tool
from app.features.tools.command_policy import CommandToolPolicy
from app.runtime.tool_contracts import ToolContext, ToolRegistry
from app.runtime.tool_runtime import ToolRuntime


def decision(tmp_path: Path, argv: list[str], cwd: str = "."):
    runtime = ToolRuntime(ToolRegistry([execute_command_tool()]))
    prepared = runtime.prepare("execute_command", {"argv": argv, "cwd": cwd})
    context = ToolContext(
        "run", "kb", [], "profile", "chat", workspace_root=str(tmp_path)
    )
    return CommandToolPolicy().evaluate(context, prepared)


def test_policy_auto_allows_known_read_only_version_query(tmp_path: Path):
    assert decision(tmp_path, ["git", "--version"]).action == "allow"
    assert decision(tmp_path, ["git", "branch", "--list"]).action == "allow"


def test_policy_denies_shell_wrappers_and_semantic_duplicates(tmp_path: Path):
    assert decision(tmp_path, ["cmd", "/c", "echo unsafe"]).action == "deny"
    semantic = decision(tmp_path, ["git", "diff"])
    assert semantic.action == "deny"
    assert "git_diff" in semantic.reason


def test_policy_requires_approval_for_install_network_and_unknown_program(tmp_path: Path):
    install = decision(tmp_path, ["pip", "install", "sample"])
    network = decision(tmp_path, ["curl", "https://example.com"])
    unknown = decision(tmp_path, ["custom-tool", "--flag"])

    assert install.action == network.action == unknown.action == "approval"
    assert "installation" in install.risk_types
    assert "network" in network.risk_types
    assert "unknown_program" in unknown.risk_types


def test_policy_requires_approval_for_git_and_file_mutations(tmp_path: Path):
    branch = decision(tmp_path, ["git", "branch", "new-branch"])
    copy = decision(tmp_path, ["copy", "source.txt", "target.txt"])

    assert branch.action == copy.action == "approval"
    assert "git_mutation" in branch.risk_types
    assert "destructive" in copy.risk_types


def test_policy_reapproves_when_target_scope_changes(tmp_path: Path):
    first = decision(tmp_path, ["custom-tool", "sub/one.txt"])
    second = decision(tmp_path, ["custom-tool", "sub/two.txt"])
    outside = decision(tmp_path, ["custom-tool", "../outside.txt"])

    assert first.rule_key != second.rule_key
    assert "outside_workspace" in outside.risk_types

    first_url = decision(tmp_path, ["curl", "https://example.com/one"])
    second_url = decision(tmp_path, ["curl", "https://example.com/two"])
    first_package = decision(tmp_path, ["pip", "install", "package-one"])
    second_package = decision(tmp_path, ["pip", "install", "package-two"])
    assert first_url.rule_key != second_url.rule_key
    assert first_package.rule_key != second_package.rule_key


def test_sensitive_paths_cannot_be_approved(tmp_path: Path):
    blocked = decision(tmp_path, ["custom-tool", ".ssh/id_custom"])
    dotenv = decision(tmp_path, ["custom-tool", ".env"])
    credential = decision(tmp_path, ["custom-tool", "--token=secret-value"])
    url_credential = decision(tmp_path, ["curl", "https://user:secret@example.com"])
    assert blocked.action == "deny"
    assert dotenv.action == "deny"
    assert credential.action == "deny"
    assert url_credential.action == "deny"
    assert "敏感路径" in blocked.reason
