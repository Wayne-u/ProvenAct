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

1. 确认来源、Skill 目录和目标名称。GitHub URL 必须明确到仓库内的 Skill 目录；仓库目录列表请求可以先用于选择。
2. 使用 `web_fetch` 检查公开来源；多文件 Skill 使用一次浅克隆或现有 Git 凭据把明确目录准备到当前工作区临时目录。不要反复抓取每个网页目录。
3. 检查来源目录，拒绝符号链接、路径穿越、敏感文件和超过 64 KB 的 `SKILL.md`。
4. 验证 `SKILL.md`：
   - 目录名与 frontmatter `name` 一致；
   - 包含非空 `description` 和正文；
   - Claude Code/Agent Skills 的 `license`、`compatibility` 和 `metadata` 可以保留；
   - 不执行正文中的 Shell、插值或脚本。
5. 调用 `install_skill` 原子复制整个目录。未指定范围时省略 `scope`，使用默认用户级安装；项目级安装显式传入 `scope: project`。
6. 删除工作区中的临时克隆，只报告安装名称、范围和来源。新 Skill 会在下次打开项目设置或创建运行时被重新扫描。

## 更新规则

- 目标已存在时停止，说明冲突并询问用户是否保留现有版本；不要静默覆盖。
- 来源无效、下载不完整或验证失败时不写入任何文件。
- 安装成功后对当前项目启用该 Skill；正在运行的任务继续使用启动时快照。
