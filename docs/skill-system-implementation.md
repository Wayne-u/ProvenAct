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

## 第二步：运行时激活、权限与上下文

状态：已完成。

完成内容：

- 运行创建时保存有界 Skill 目录快照；显式 Skill 在第一次模型调用前形成活动快照。
- 增加稳定的 `invoke_skill` 和受当前 Skill 根目录约束的 `read_skill_resource`。
- 自动 Skill 必须在任务工具前独占一批调用；运行内只允许一个 Skill。
- Skill 正文作为受基础系统规则约束的系统工作流消息注入，工具结果只保留激活收据。
- `allowed-tools` 在工具定义和执行守卫两层收紧，不能扩大原有 Shell 或写权限。
- 活动 Skill、工具白名单和正文进入 ToolLoop checkpoint；Fork 会复制相同快照。
- Handoff 只增加名称、版本、SHA 和调用方式，不保存正文。
- Run API 暴露精简的活动 Skill 摘要及活动 Skill、工具 Tail token。

删除与取舍：

- 没有加入信任确认、多 Skill、fork Agent、脚本自动执行或旧 checkpoint 分支。
- 重新运行只复用显式选择的 Skill 名称，并重新扫描当前目录；模型自动选择不被强制复用。

验证：

- Skill、工具循环、运行时、Session Memory 和压缩相关测试：62 项通过。
- Skill、Chat、Tool Runtime 相关 Ruff 检查：通过。

## 第三步：项目设置与斜杠命令 UI

状态：已完成。

完成内容：

- 将知识库挂载和 Shell 策略收拢到统一“项目设置”入口，默认打开 Skills 页签。
- Skills 页提供搜索、状态筛选、列表与只读 Markdown 详情，并展示来源、版本、路径、SHA、允许工具和错误。
- 启用状态使用中性开关，切换后立即更新当前项目后续可用命令。
- 启用、有效且允许手动调用的 Skill 动态加入斜杠命令；`/help` 使用同一动态命令目录。
- `/skill-name` 创建运行时使用结构化的 `requested_skill` 和 `skill_arguments`，活动运行仍使用其后端不可变快照。
- 移动端将双栏 Skill 视图改为纵向布局，列表和详情均支持键盘原生控件。

删除与取舍：

- 删除独立的知识库挂载弹窗和 Shell 策略弹窗入口，Shell 编辑器改为项目设置内嵌面板。
- 删除旧 `ShellPolicyDialog` 组件及对应测试名称，没有保留新旧两套设置状态。
- 没有加入 Skill 创建、编辑、删除、安装或远程市场入口。

验证：

- `npm test`：23 个测试文件、83 项测试通过。
- `npm run build`：TypeScript 与生产构建通过。
- `npm run lint`：通过。
- `npm run lint:dead-code`：通过。

## 第四步：精简上下文 UI 与准确统计

状态：已完成。

完成内容：

- 上下文环继续严格使用 `used_tokens / input_limit`，真实剩余量改为 `input_limit - used_tokens`。
- 预算 API 改为系统指令、工具 Schema、Skill 目录、活动 Skill、语义状态、Session Memory、对话、历史工具和当前工具九个互斥输入项，其和等于 `used_tokens`。
- 增加 generation、13K 自动压缩剩余阈值和缓存命中统计。
- 工具 Schema、Skill 目录和活动 Skill token 固化进运行快照；Skill 自动激活收紧工具后同步更新 Schema token。
- 活动运行通过运行快照更新工具和 Skill 占用，不在每次工具调用后请求预算；运行开始、压缩完成和运行结束刷新完整预算。
- 上下文面板默认只展示四个汇总组，原始互斥项放入默认收起的“详情”。
- 正在压缩时面板只显示一行中性状态。
- 将上下文压力测量从 569 行的预算组装模块拆到独立模块，保持文件职责和长度边界。

删除与取舍：

- 删除语义含混的 `available_tokens`，没有保留字段别名。
- 删除与 Memory、对话和历史工具重复的 API `conversation_context_tokens` 汇总项。
- 删除原八行平铺布局、运行结束后刷新提示和旧前端预算映射。
- 删除两个通过把上下文构建函数替换为 `None` 来穿透流程的无效测试桩，保留 CAS 与 Handoff 的公开行为验证。

验证：

- 上下文、Chat、Skill、Session Memory、工具输出和工作区回退相关后端测试：104 项通过。
- `ruff check backend`：通过。
- `npm test`：23 个测试文件、85 项测试通过。
- `npm run build`、`npm run lint`、`npm run lint:dead-code`：通过。
