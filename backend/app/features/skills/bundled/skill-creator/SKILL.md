---
name: skill-creator
description: 创建或更新与 Claude Code、Codex 和 LocalRAG 兼容的 Skill。用户要求设计工作流 Skill、修改 SKILL.md、增加渐进式资源或检查 Skill 质量时使用。
metadata:
  short-description: 创建或更新兼容的 Skill
---

# Skill Creator

创建简洁、可触发且可验证的文件系统 Skill。

## 工作流

1. 根据用户目标确认 2–3 个具体触发示例；已有清晰示例时直接继续。
2. 确认目标范围。项目 Skill 使用 `.claude/skills/<name>`；用户没有指定且希望跨项目复用时，使用用户 Skill 安装流程。
3. 使用小写字母、数字和连字符命名，目录名必须与 frontmatter `name` 一致，名称不超过 64 个字符。
4. 更新时先读取现有 `SKILL.md` 和它直接引用的资源。只在确有复用价值时增加 `scripts/`、`references/` 或 `assets/`。
5. 使用精确文件编辑在工作区内创建或修改 Skill。项目级 Skill 可以直接写入 `.claude/skills/<name>`；用户级 Skill 先在工作区完成并验证，再加载 `skill-installer`，按其脚本流程安装该绝对目录。
6. 重新读取最终文件，检查 frontmatter、正文和引用路径。

## SKILL.md 格式

默认只写跨产品通用字段：

- `name`：必填，必须与目录名一致。
- `description`：必填，在同一段说明能力和触发场景。
- `metadata.short-description`：可选，只用于简短的人类可读摘要。

只有用户明确需要调用控制时才增加 `argument-hint`、`when_to_use`、`user-invocable` 或 `disable-model-invocation`。文件类型或目录范围明确的工作流可以增加 Claude Code 兼容的 `paths`，使用工作区相对的 gitignore 风格模式，例如 `["**/*.pdf", "docs/**"]`；不属于文件工作流时不要添加。第三方声明可保留 `license` 和 `compatibility`。不要生成 LocalRAG 专用字段。

最小示例：

```markdown
---
name: review-api
description: 审查 API 变更的兼容性与安全性。用户要求检查接口设计、Schema 或迁移风险时使用。
---

# API Review

1. 定位公开接口和调用方。
2. 检查输入校验、权限、错误语义和迁移影响。
3. 按严重程度报告有证据的问题。
```

## 内容原则

- 假设模型具备通用知识，只写项目特有流程、约束和资源导航。
- 正文使用命令式表达，核心步骤放在 `SKILL.md`，详细资料按需放入一层引用文件。
- `SKILL.md` 保持在 500 行以内；不要在正文和引用文件重复同一内容。
- 不要求加载阶段执行脚本、Shell、模板插值或外部请求。

## 完成检查

- Skill 目录、文件名和 `name` 完全一致。
- YAML 可解析，`name`、`description` 和正文非空。
- `description` 能从用户表述中可靠触发。
- `paths` 如存在，只描述该 Skill 真正适用的文件范围，不写绝对路径或 `..`。
- 引用资源真实存在且位于 Skill 根目录内。
- 没有占用上下文但不影响执行的背景说明或占位文件。
