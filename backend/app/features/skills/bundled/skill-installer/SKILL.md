---
name: skill-installer
description: 从 GitHub 仓库或当前工作区安装 Claude Code、Codex 和 Agent Skills 格式的 Skill。用户要求列出、安装或更新第三方 Skill 时必须先使用此 Skill。
metadata:
  short-description: 从 GitHub 或工作区安装 Skill
---

# Skill Installer

默认把 Skill 安装到用户级目录，使其对所有项目可用。只有用户明确要求项目级安装时，才使用 `.claude/skills/<name>`。

## 安装来源

- 用户直接提供的 Skill 目录。
- GitHub 仓库中的明确目录或 URL。
- 用户只要求查看可安装内容时，先列出来源中的 Skill 名称和是否已存在，不执行写入。

## 工作流

1. 确认来源和安装范围。GitHub 来源使用完整仓库 URL 或明确的 `tree` 目录 URL；本机来源使用绝对目录。未指定范围时使用 `user`。
2. 使用普通 Shell 运行本 Skill 自带的唯一入口；加载时会把解释器和 Skill 根目录占位符展开为实际绝对路径：

   `& "${PROVENACT_PYTHON}" "${CLAUDE_SKILL_DIR}\scripts\install.py" --source "<完整 URL 或绝对目录>" --scope user|project`

   脚本从当前 Run 的 Shell 环境读取权威工作区，不接受工作区参数。

3. 脚本会在私有临时目录下载 GitHub 仓库、发现其中的 Skill，并执行以下校验：
   - 目录名与 frontmatter `name` 一致；
   - 包含非空 `description` 和正文；
   - Claude Code/Agent Skills 的 `license`、`compatibility` 和 `metadata` 可以保留；
   - 拒绝符号链接、路径穿越、敏感文件和超过 64 KB 的 `SKILL.md`；
   - 不执行正文中的 Shell、插值或脚本。
4. 读取脚本输出的单个 JSON 对象。失败后可以继续使用现有 Shell、文件和网络工具定位来源或参数问题；只有修正了问题才再次执行。
5. 报告已安装、已存在和无效的 Skill。新 Skill 从下一次运行的目录快照开始生效。

## 更新规则

- 目标已存在且内容相同时返回 `unchanged` 成功；内容不同时停止并说明冲突，不覆盖。
- 来源无效、下载不完整或验证失败时不写入任何文件。
- 安装成功后对当前项目启用该 Skill；正在运行的任务继续使用启动时快照。
