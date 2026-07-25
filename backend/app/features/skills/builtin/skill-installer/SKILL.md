---
name: skill-installer
description: 将用户提供或 GitHub 仓库中的 UTF-8 文本 Skill 安装到当前 LocalRAG 项目。用户要求列出来源、安装或更新第三方 Skill 时使用。
version: '1'
argument-hint: '<GitHub URL、仓库路径或 Skill 内容>'
when_to_use: 用户希望从公开或已有凭据可访问的 GitHub 来源安装 Skill，或把给定 Skill 内容加入当前项目。
allowed-tools: [inspect_repository, search_code, read_file, read_tool_output, edit_file, shell]
---

# Skill Installer

把 Skill 安装到当前项目的 `.claude/skills/<name>`。不要修改 LocalRAG 内置目录或用户私有状态目录。

## 安装来源

- 用户直接提供的 `SKILL.md` 和文本资源。
- GitHub 仓库中的明确目录或 URL。
- 用户只要求查看可安装内容时，先列出来源中的 Skill 名称和是否已存在，不执行写入。

## 工作流

1. 确认来源、Skill 目录和目标名称。GitHub URL 必须明确到仓库内的 Skill 目录。
2. 检查 `.claude/skills/<name>`；目标已存在时停止并询问是更新还是保留，不覆盖。
3. 对 GitHub 来源只用 `shell` 获取目录清单和文件内容，不用 Shell 写入项目文件。公开仓库使用 GitHub API 或 raw 内容；私有仓库仅使用环境中已有的 `gh` 凭据。
4. 输出被截断时，用 `read_tool_output` 分页取得完整文本。
5. 拒绝符号链接、路径穿越、二进制资源和超过 64 KB 的 `SKILL.md`。首版只安装 UTF-8 文本文件。
6. 验证 `SKILL.md`：
   - 目录名与 frontmatter `name` 一致；
   - 包含非空 `description` 和正文；
   - 只使用 LocalRAG 支持的 frontmatter 字段；
   - `allowed-tools` 不能扩大当前项目权限。
7. 使用 `edit_file` 逐个创建目标文本文件。不要创建 README、安装日志或兼容副本。
8. 重新读取已安装的 `SKILL.md`，核对内容和资源引用，再报告安装路径与来源。

## 更新规则

- 更新前读取现有文件并说明将改变的文件。
- 使用精确编辑和当前 SHA，不删除目标目录内未被来源明确替代的用户文件。
- 来源无效、下载不完整或验证失败时不写入任何文件。
- 不自动启用被当前项目禁用的同名 Skill；启用状态由项目设置控制。
