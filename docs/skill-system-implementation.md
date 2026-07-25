# Skill 系统实施记录

## 固定决策

- Skill 来源为项目 `.claude/skills` 和本机用户 Skill 目录。
- 同名项目 Skill 覆盖用户 Skill，不进行来源回退。
- 新 Skill 默认启用，禁用状态按项目保存。
- 单次运行最多激活一个 Skill，支持模型自动调用和 `/skill-name` 显式调用。
- 不执行 Skill 加载阶段的 Shell、插值或脚本。
- 不保留旧接口、双 Schema 或兼容分支。

## 第一步：目录、校验、持久化和 API

状态：已完成。

完成内容：

- 增加严格的 `SKILL.md` frontmatter 和 UTF-8 正文解析。
- 增加项目、用户双来源扫描及项目优先规则。
- 增加大小、名称、未知字段、符号链接和路径边界校验。
- 增加按项目保存的禁用记录，新发现 Skill 默认启用。
- 增加 Skill 列表、详情和状态切换 API，状态切换使用 SHA 并发校验。
- 用户 Skill 目录纳入应用私有状态目录初始化。

删除与取舍：

- 没有增加旧格式、额外目录或扫描失败后的回退路径。
- 列表接口不返回正文，完整内容只由详情接口读取。

验证：

- `pytest backend/tests/test_skills.py backend/tests/test_projects.py -q`：10 项通过。
- `ruff check` 覆盖 Skill 模块、项目模型、配置、入口和新增测试：通过。

剩余步骤：

- 运行时激活、工具权限和上下文快照。
- 项目设置与动态命令 UI。
- 上下文预算 UI 精简。
- 全量测试和死代码清理。
