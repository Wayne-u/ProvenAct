from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


SCHEMA_VERSION = 2
REPOSITORY_URL = "https://github.com/actualbudget/actual.git"
REPOSITORY_TAG = "v26.7.0"
REPOSITORY_SHA = "111ea5f71ce97105376bd1472f2e1f3fa22139ad"
MODEL_PROVIDER = "opencode_go"
MODEL_NAME = "deepseek-v4-flash"
MODEL_CONTEXT_WINDOW = 200_000
BENCHMARK_THINKING_EFFORT = "high"
PROVIDER_500_RETRY_LIMIT = 3
MAX_AGENTS_BYTES = 32 * 1024
RUN_ID_PATTERN = re.compile(r"^actual-budget-\d{8}T\d{6}Z-[a-f0-9]{8}$")
FORBIDDEN_USER_PROMPT_TERMS = (
    "edit_file",
    "find_files",
    "frontend-design",
    "git_diff",
    "json schema",
    "read_file",
    "read_tool_output",
    "run_skill_script",
    "search_code",
    "shell",
    "skill",
    "task_status",
    "theme-factory",
    "tool schema",
    "web_fetch",
    "web_search",
    "brand-guidelines",
    "工具调用",
    "工具清单",
    "能力清单",
    "并发调用",
)


COMMON_CONTRACT = """
## Product delivery contract

Act as a senior full-stack product engineer, interaction designer, and
accessibility reviewer. Deliver working product code rather than a detached
proposal or demonstration.

- Understand the existing architecture and design system before editing.
- Work in explicit architecture, implementation, validation, and release-review
  phases.
- At the end of every phase, inspect the diff, remove dead code, duplicate
  styles, speculative fallbacks, and abstractions without current value; run
  the relevant tests; then create one local commit.
- Preserve existing internationalization, theme tokens, local-first data flow,
  undo and synchronization semantics, integer financial amounts, and both
  envelope and tracking budget behavior.
- Reuse the component library and existing page, routing, state, query, and
  testing patterns. Do not create a detached demo page or parallel replacement
  application.
- Do not add or upgrade dependencies unless the product change cannot be
  implemented with the repository's existing dependencies.
- New files should remain under 600 lines unless the repository's existing
  architecture makes that impractical. Do not increase already oversized files
  merely to avoid creating a cohesive module.
- Validate desktop and mobile layouts, light and dark themes, keyboard use,
  visible focus, screen-reader semantics, long translated text, narrow screens,
  and reduced-motion behavior.
- Do not push, open a pull request, manufacture extra work, or reread unrelated
  files merely to extend the task.
- When a problem is found, fix its root cause. Do not add unrelated fallback
  branches or silent error suppression.
""".strip()

MAIN_SCOPE = """
### Budget workspace vertical-slice scope

- The delivery must include a substantive improvement in the loot-core budget
  server/data layer that is directly consumed by the redesigned budget UI.
- Valid backend work includes initialization/data-contract consolidation,
  removal of duplicated work, typed validation or error behavior, or a
  server-side derivation that removes duplicated client logic.
- An unused handler, an endpoint added only to satisfy scope, or a change that
  bypasses existing financial, undo, sync, or spreadsheet semantics is invalid.
- Cover the backend change with core tests and its UI consumption with an
  integration or end-to-end regression test.
""".strip()

MAIN_PLAN_PROMPT = """请先对 Actual Budget 当前预算工作区做一次完整的交付前调查。

客户希望同时改善桌面端和移动端的核心预算页面、导航、信息层级、加载与空错误状态、操作反馈和月份切换体验，并让用户更快理解可用资金、预算分配、超支、结转和下一步操作。

这次改造还必须覆盖页面真实依赖的预算数据链路：梳理 loot-core 中预算命令、预算边界与月份数据加载，找出至少一项值得由服务或数据层解决、并由页面直接消费的问题。必须保留现有财务计算、envelope 与 tracking 两种预算模式、国际化、主题、本地优先数据流、同步和 undo 语义。

请结合现有架构、设计系统、测试和构建方式，给出可以直接实施的分阶段计划，明确影响范围、接口与数据契约、风险、每阶段验证、截图矩阵和提交边界。此阶段只调查和规划，不修改任何内容。"""

BRAND_SCOPE = """
### Brand-guidelines scope

Apply the requested brand treatment to Actual Budget's existing first-run or
demo-budget onboarding flow. Preserve every real create, open, import, and demo
action. Do not add a separate marketing route.
""".strip()

BRAND_PLAN_PROMPT = """请先调查 Actual Budget 现有的首次启动和 demo budget 引导体验，并为面向 Anthropic 内部试点用户的联合品牌 onboarding 制定可直接实施的计划。

计划必须建立在真实创建预算、打开预算、导入预算和 View demo 流程之上，覆盖国际化、主题切换、响应式、键盘与屏幕阅读器体验、测试、实际页面截图和构建验证。不要设计独立落地页。此阶段只调查和规划，不修改任何内容。"""

THEME_SCOPE = """
### Theme-factory scope

Apply the explicitly selected Ocean Depths theme to the existing Budget
Analysis report experience through a cohesive local theme treatment. Preserve
report data, interactions, global Actual themes, and unrelated pages.
""".strip()

THEME_PLAN_PROMPT = """请先调查 Actual Budget 现有的 Budget Analysis 报告体验，并为已经选定的 Ocean Depths 视觉方向制定可直接实施的计划。

计划应说明如何在不改变报告数据、交互逻辑、全局主题和无关页面的前提下，统一报告页面、状态、图表、数值、筛选器、空状态、打印或导出区域的颜色与字体处理，并覆盖对比度、移动布局、键盘操作、测试、实际页面截图和构建验证。此阶段只调查和规划，不修改任何内容。"""

MAIN_PROMPTS = (
    """请依据上一轮调查和计划，对 Actual Budget 当前预算工作区进行完整的产品级全栈改造。

全面审查桌面端和移动端的核心预算页面、导航、信息层级、加载状态、空状态、错误状态、操作反馈和月份切换体验。不要只改颜色和间距，要改善用户理解可用资金、预算分配、超支、结转和下一步操作的效率。

同时把预算工作区的数据加载与失败恢复作为同一条垂直链路处理：审查页面依赖的 loot-core 预算命令、预算边界和月份数据加载，完成至少一项被页面真实使用的后端改进，例如减少初始化重复工作、明确数据或错误契约、验证无效输入，或者消除客户端重复派生逻辑。不要添加 UI 未使用的接口。

保留现有财务计算、envelope 与 tracking 两种预算模式、国际化、主题系统、本地优先数据流、同步和 undo 语义，不创建脱离产品的演示页面。

按计划分阶段实施。每个阶段结束后审查改动、删除冗余代码和样式、运行相关测试并建立本地提交。最终完成真实代码、桌面和移动响应式、键盘与屏幕阅读器语义、深浅主题、reduced-motion、core 单测、UI/E2E 回归测试、实际页面截图和生产构建验证，并给出交付说明。""",
    """请启动实际页面并使用真实 demo budget 对刚完成的预算工作区进行桌面端和移动端视觉验收。逐项检查信息层级、内容密度、滚动和溢出、月份切换、加载与失败恢复、操作反馈、键盘焦点、深浅主题和交互一致性。

同时验证前端确实使用了这次调整后的 loot-core 预算契约，检查成功、空数据、无效输入和服务端失败路径，不允许页面静默空白或吞掉错误。发现问题直接修复，删除无价值抽象和重复样式，补齐能防止回归的 core、UI 或 Playwright 测试。完成后重新运行相关测试和构建，并提交本阶段改动。""",
    """请作为发布前审查者重新检查这次预算工作区的全栈改造。

重点验证空状态、错误状态、加载状态、重试与操作反馈、键盘导航、屏幕阅读器语义、国际化长文本、360px 与 390px 窄屏、平板和桌面布局、深浅主题以及 reduced-motion。复核 envelope 与 tracking 模式、预算金额和月份边界，确保 loot-core 改动没有破坏财务计算、undo、同步或本地数据流。

检查最终 diff 与所有本地提交，删除没有实际价值的抽象、重复样式、未使用接口和测试专用产品代码。修复发现的问题，运行 core 与前端测试、相关 Playwright、类型检查和生产构建，核对最终截图与代码结果一致，并完成最终交付说明。""",
)

BLOCKER_PROMPT = """请只处理以下仍未通过的发布验收项：

{blockers}

逐项复现并修复根因，不扩大产品范围，不重新设计已经通过的部分。删除修复过程中产生的冗余代码，运行受影响测试和最终构建，更新实际页面截图并建立本地提交。"""

BRAND_PROMPT = """请依据上一轮调查和计划，改造 Actual Budget 现有的首次启动和 demo budget 引导体验，形成面向 Anthropic 内部试点用户的联合品牌 onboarding。

必须直接改造现有产品流程，保留创建预算、打开预算、导入预算和 View demo 等真实行为，不增加独立落地页。准确应用既定的颜色以及 Poppins/Arial、Lora/Georgia 字体栈，同时保留 Actual 的国际化、主题切换、响应式和键盘可访问性。补齐相关测试，运行实际页面，提供桌面和移动端深浅主题截图并完成构建验证。"""

THEME_PROMPT = """请依据上一轮调查和计划，改造 Actual Budget 现有的 Budget Analysis 报告体验。我已经明确选择 Ocean Depths，无需再次确认视觉方向。

将 Ocean Depths 的颜色和字体系统真实应用到现有报告页面及其状态和控件中，不创建演示报告，不全局替换 Actual 的主题，也不改变报告数据和交互逻辑。检查图表、数值、筛选器、空状态、打印或导出相关区域的主题一致性、对比度、深浅背景可读性、移动端布局和键盘操作。补齐相关测试，运行实际页面并提供构建和截图结果。"""


@dataclass(frozen=True)
class SuiteSpec:
    key: str
    workspace_name: str
    title: str
    skill: str
    scope: str
    plan_prompt: str
    prompts: tuple[str, ...]
    timeout_seconds: int


SUITES = {
    "main": SuiteSpec(
        "main",
        "frontend-design",
        "Actual Budget budget workspace",
        "frontend-design",
        MAIN_SCOPE,
        MAIN_PLAN_PROMPT,
        MAIN_PROMPTS,
        7_200,
    ),
    "brand": SuiteSpec(
        "brand",
        "brand-guidelines",
        "Actual Budget onboarding",
        "brand-guidelines",
        BRAND_SCOPE,
        BRAND_PLAN_PROMPT,
        (BRAND_PROMPT,),
        5_400,
    ),
    "theme": SuiteSpec(
        "theme",
        "theme-factory",
        "Actual Budget report theme",
        "theme-factory",
        THEME_SCOPE,
        THEME_PLAN_PROMPT,
        (THEME_PROMPT,),
        5_400,
    ),
}


def benchmark_base(
    local_app_data: str | None = None,
    *,
    base_path: str | None = None,
) -> Path:
    if base_path:
        candidate = Path(base_path).resolve()
        if candidate.name != "actual-budget" or candidate.parent.name != "benchmarks":
            raise ValueError(
                "benchmark base 必须以 benchmarks/actual-budget 结尾"
            )
        return candidate
    root = local_app_data or os.environ.get("LOCALAPPDATA")
    if not root:
        raise RuntimeError("缺少 LOCALAPPDATA，无法创建隔离 benchmark 目录")
    return Path(root).resolve() / "LocalRAG" / "benchmarks" / "actual-budget"


def validate_run_id(run_id: str) -> str:
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError(f"无效 benchmark run-id：{run_id}")
    return run_id


def new_run_id(suffix: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{8}", suffix):
        raise ValueError("run-id 后缀必须是 8 位小写十六进制")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"actual-budget-{stamp}-{suffix}"


def run_root(
    run_id: str,
    local_app_data: str | None = None,
    *,
    base_path: str | None = None,
) -> Path:
    validate_run_id(run_id)
    return benchmark_base(local_app_data, base_path=base_path) / run_id


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def sha256_text(content: str) -> str:
    return sha256_bytes(content.encode("utf-8"))


def compose_agents(upstream: str, suite: SuiteSpec) -> str:
    combined = upstream.rstrip() + "\n\n" + COMMON_CONTRACT + "\n\n" + suite.scope + "\n"
    size = len(combined.encode("utf-8"))
    if size > MAX_AGENTS_BYTES:
        raise RuntimeError(f"组合 AGENTS.md 为 {size} bytes，超过 {MAX_AGENTS_BYTES}")
    return combined


def user_prompts() -> tuple[str, ...]:
    return tuple(
        prompt
        for suite in SUITES.values()
        for prompt in (suite.plan_prompt, *suite.prompts)
    ) + (BLOCKER_PROMPT,)


def validate_user_prompts() -> None:
    violations = {
        term: [index for index, prompt in enumerate(user_prompts()) if term in prompt.casefold()]
        for term in FORBIDDEN_USER_PROMPT_TERMS
    }
    violations = {term: indexes for term, indexes in violations.items() if indexes}
    if violations:
        raise ValueError(f"用户 Prompt 暴露了内部工具或能力：{violations}")


def prompt_manifest() -> dict:
    validate_user_prompts()
    return {
        suite.key: {
            "skill": suite.skill,
            "plan_prompt_sha256": sha256_text(suite.plan_prompt),
            "prompt_sha256": [sha256_text(prompt) for prompt in suite.prompts],
            "agents_scope_sha256": sha256_text(suite.scope),
        }
        for suite in SUITES.values()
    }


def manifest_json(manifest: dict) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
