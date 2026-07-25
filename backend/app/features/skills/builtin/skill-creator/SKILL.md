---
name: skill-creator
description: 创建或更新 LocalRAG Skill。用户要求设计新的工作流 Skill、修改现有 SKILL.md、增加按需资源或检查 Skill 质量时使用。
version: '1'
argument-hint: '[名称或目标]'
when_to_use: 用户希望创建、更新、精简或验证当前项目中的 Skill。
allowed-tools: [inspect_repository, search_code, read_file, edit_file]
---

# Skill Creator

为当前 LocalRAG 项目创建简洁、可触发且可验证的 Skill。

## 工作流

1. 根据用户目标确认 2–3 个具体触发示例；已有清晰示例时直接继续。
2. 检查 `.claude/skills` 中是否已有同名 Skill。更新时先读取现有 `SKILL.md` 和被它直接引用的资源。
3. 使用小写字母、数字和连字符命名，目录名必须与 frontmatter `name` 一致，名称不超过 64 个字符。
4. 默认创建 `.claude/skills/<name>/SKILL.md`。只在确有复用价值时增加 `scripts/`、`references/` 或 `assets/`。
5. 使用 `edit_file` 创建或修改文件。不要生成 README、安装指南、变更日志或重复说明。
6. 重新读取最终文件，检查 frontmatter、正文、引用路径和工具权限。

## LocalRAG frontmatter

只使用以下字段，未知字段会使 Skill 无效：

- `name`：必填，必须与目录名一致。
- `description`：必填，同时说明能力和触发场景，最多 250 字符。
- `version`：可选。
- `argument-hint`：可选的斜杠命令参数提示。
- `when_to_use`：可选的自动触发补充，最多 500 字符。
- `allowed-tools`：可选，只能收紧当前运行已有工具。
- `user-invocable`：可选，默认 `true`。
- `disable-model-invocation`：可选，默认 `false`。

最小示例：

```markdown
---
name: review-api
description: 审查 API 变更的兼容性与安全性。用户要求检查接口设计、Schema 或迁移风险时使用。
allowed-tools: [search_code, read_file]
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
- `allowed-tools` 不得用于扩大 Shell、写入、网络或工作区边界权限。
- 不要求加载阶段执行脚本、Shell、模板插值或外部请求。

## 完成检查

- Skill 目录、文件名和 `name` 完全一致。
- YAML 可解析且只含受支持字段。
- `description` 能从用户表述中可靠触发。
- 引用资源真实存在且位于 Skill 根目录内。
- 没有占用上下文但不影响执行的背景说明或占位文件。
