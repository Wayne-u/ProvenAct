# Skill 系统实施记录

> 历史记录：本文保留 Skill 演进过程，其中 Session Memory、Handoff、Receipt 和旧上下文
> UI 的描述不代表当前运行时。现行上下文设计见
> [`context-management-refactor-worklog.md`](context-management-refactor-worklog.md)。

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
- 增加稳定的 `invoke_skill`；Skill 资源通过现有 `read_file @skill/...` 读取，并受当前 Skill 根目录约束。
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

## 第五步：整体验收、测试清理与文档收尾

状态：已完成。

完成内容：

- 增加 Skill 管理 E2E，覆盖详情查看、禁用、重新启用、动态命令显隐和显式参数提交。
- 增加运行快照隔离回归：运行创建后磁盘上的 `SKILL.md` 变化不会修改该运行的正文和 SHA。
- 增加 checkpoint 往返回归：活动 Skill、工作流系统消息和收紧后的工具权限能够完整恢复。
- 更新既有 E2E，使知识库操作统一经过项目设置，使上下文断言对应四组摘要和默认收起的详情。
- E2E 后端和前端改为每次分配隔离端口，始终启动当前工作区代码，不复用可能已经过期的开发服务。

删除与取舍：

- 保留安全、快照、权限、预算和公开交互行为测试；没有增加对扫描辅助函数、静态调用顺序或固定长文案的断言。
- 前一步已删除两个绕过真实上下文构建的无效测试桩；最终审查未发现可继续删除而不损失行为覆盖的 Skill 测试。
- 没有为固定端口或旧开发服务增加探测、复用和回退分支。

最终验证：

- `.\.venv\Scripts\python.exe -m pytest backend\tests`：390 项通过，存在 1 条第三方 Starlette/httpx 弃用警告。
- `.\.venv\Scripts\python.exe -m ruff check backend`：通过。
- `.\.venv\Scripts\python.exe -m vulture backend\app --min-confidence 80`：通过，无报告。
- `npm test`：23 个测试文件、85 项测试通过。
- `npm run build`：通过，仅有既存的大分块体积警告。
- `npm run lint`、`npm run lint:dead-code`：通过。
- `npm run test:e2e`：7 项通过，包括 Skill 查看、禁用、重新启用和 `/review backend` 结构化提交。

已知限制：

- 项目设置 UI 只管理本地 Skill，不提供创建、编辑、删除或远程市场。
- 单次运行只允许一个 Skill；Skill 不能扩大项目已有的工具、Shell 或写入权限。
- Skill 加载不执行脚本、Shell 或插值，资源只能通过受根目录约束的分页读取工具访问。

## 后续增强：内置系统 Skill

状态：已完成。

完成内容：

- 增加仓库内 `system` Skill 来源，形成 `system → user → project` 的覆盖顺序；高优先级同名 Skill 无效时不回退。
- 内置 LocalRAG 版 `skill-creator`，用于创建和更新符合严格 Schema 的项目 Skill。
- 内置 LocalRAG 版 `skill-installer`，用于把用户提供或 GitHub 来源的 UTF-8 文本 Skill 安装到当前项目。
- 系统 Skill 默认启用，并复用按项目禁用表；API、运行快照和项目设置显示“内置”来源。
- 安装器只用 Shell 获取远程清单和文本，项目文件始终通过 `edit_file` 写入；不支持二进制资源或静默覆盖。

删除与取舍：

- 没有扫描 Codex 私有 `.codex/skills/.system`，运行时只依赖仓库随应用发布的确定版本。
- 没有增加旧来源别名、来源回退或第二套禁用表。

验证：

- 后端全量：391 项通过。
- 前端全量：23 个测试文件、86 项测试通过。
- Ruff、Vulture、前端构建、Lint 和 dead-code：通过。
- E2E：7 项通过，项目设置可看到两个内置 Skill。

## 后续修复：Skill 识别与运行界面稳定性

状态：已完成。

完成内容：

- 将运行快照中的 Skill 目录明确为内置、用户和项目 Skill 的权威来源；用户询问可用 Skill 时模型直接依据目录回答，不再搜索工作区文件。
- 目录同时列出手动与自动调用能力；只有允许自动调用的 Skill 才能使用 `invoke_skill`。
- 斜杠命令使用键盘切换时自动将当前选项滚动到可视区域，动态命令数量变化时同步校正选择边界。
- 实时事件跟随改为无动画定位，避免密集事件刷新排队；运行结束后自动收起过程轨迹，回答正文不再与展开的过程持续堆叠。

删除与取舍：

- 没有增加扫描回退、Skill 文件猜测或第二套命令状态。
- 没有照搬异步建议缓存；当前命令过滤为同步数据，只保留稳定选择所需的边界与可见性处理。

验证：

- 内置 Skill 目录提示、长命令菜单键盘导航和运行结束自动收起均增加公开行为测试。
- 后端全量：391 项通过；Ruff 与 Vulture 通过。
- 前端全量：23 个测试文件、88 项通过；构建、Lint 与 dead-code 通过。
- E2E：7 项通过。

## 渐进式披露改进：元数据目录与正文快照

状态：已完成。

完成内容：

- 将运行目录升级为 v2 元数据快照，目录只保存名称、调用能力、来源、路径、SHA 和正文 token，不再保存正文。
- 新增按完整 `SKILL.md` SHA 去重的正文 Blob；运行创建时在同一事务中固化正文，后续磁盘修改不影响已有运行。
- 删除固定 6000 token 活动正文限制，继续保留 64 KB 文件校验，实际准入交给运行上下文预算。
- 目录仍限制为输入窗口的 1% 且不超过 2K token；超限时依次省略手动专用项、压短说明、降为名称目录并稳定截断。
- 增加 v1 快照切换迁移：历史消息保留，旧 Skill 快照清空，含旧快照的非终态运行取消。

删除与取舍：

- 删除正文型 `SkillSnapshot` 和旧 6000 token 校验。
- 不保留 v1 解析器、字段别名或正文复制路径。
- 设置详情仍按需读取当前磁盘正文；运行时正文只读取不可变 Blob。

验证：

- `pytest backend/tests/test_skills.py backend/tests/test_skill_snapshot_migration.py backend/tests/test_project_chat_migration.py backend/tests/test_chat.py -q`：33 项通过。
- Skill、Chat、持久化与新增测试 Ruff 检查：通过。

## 渐进式披露改进：原子激活与上下文替换

状态：已完成。

完成内容：

- 显式 `/skill-name` 从第一次模型请求开始只注入活动正文，不再同时携带 Skill 目录。
- 自动 `invoke_skill` 改为一次原子状态转换：从正文 Blob 加载工作流、移除目录、收紧工具、校验下一次请求预算，再使用 CAS 提交运行状态。
- 激活准入改为正文注入后仍至少保留 10K token 工具上下文；低于阈值时返回模型可纠正的工具错误，不写活动 Skill 或成功事件。
- 自动激活工具结果只返回名称、版本、来源和 SHA，不返回目录元数据副本或正文。
- 修复原激活回调返回状态文字导致工具循环提前 `policy_stop` 的问题；成功激活后继续下一次模型请求。
- 当时在第一个普通任务工具后释放目录；该策略已被下文“通用 Skill 路由与路径条件披露”替换，因为文件类型可能只能在只读检查后确认。
- ToolLoopState 保存真实输入上限和当前工具 Schema token，审批 checkpoint 恢复后按活动工具集合计算上下文容量。
- 活动正文继续作为固定工作流上下文；Handoff 只保留名称、版本、SHA 和调用方式。

删除与取舍：

- 将 Skill 状态转换从工具会话组装文件拆到独立模块，删除旧的先改内存后写数据库路径。
- 删除 `invoke_skill` Tool Result 中的完整 Activation 结构和重复目录读取函数。
- 不增加激活重试、第二 Skill、预算 fallback 或权限扩张。

验证：

- Skill、工具循环、审批、上下文压缩、Tail 和 Session Memory 相关测试：80 项通过。
- 新增完整两轮模型测试，断言首轮只有目录、第二轮只有活动正文且 `invoke_skill` 已消失。
- Ruff 检查：通过。

## 渐进式披露改进：调用轨迹与上下文 UI

状态：已完成。

完成内容：

- 显式 Skill 在运行创建时写入与自动调用相同的 `skill_activated` 事件。
- 运行轨迹使用紧凑中性行展示 `Skill · 名称` 和“自动加载/显式加载”，不显示正文、参数、根目录、来源或 SHA。
- Skill 事件纳入过程时间线，但不混入可折叠的普通工具详情。
- 上下文面板继续使用运行快照本地替换工具 Schema、目录、活动正文和当前工具 token，不因 Skill 事件额外请求预算接口。
- 活动 Skill 快照中目录 token 必须为 0；环形占用和剩余量按互斥统计即时重算。

删除与取舍：

- 没有增加 Skill 专属颜色、展开面板或第二套运行状态。
- 不把激活事件伪装成普通工具执行，也不在轨迹复制 Tool Result 元数据。

验证：

- 后端 Skill 与 Chat 测试：29 项通过。
- 前端全量：23 个测试文件、89 项通过。
- 前端生产构建、ESLint 和 dead-code 检查：通过；仅保留既存分块体积警告。

## 渐进式披露改进：确定性与真实端到端验收

状态：已完成。

完成内容：

- 增加独立 OpenAI-compatible 确定性模型服务，对首次目录披露、自动激活后的正文替换、工具权限收紧和 Session Memory 提交做协议级断言。
- 前端 Skill E2E 不再拦截运行创建请求，实际完成自动 `invoke_skill` 和显式 `/review` 两条运行，并在运行中验证目录 token 为 0、活动 Skill token 大于 0。
- 前端 E2E 使用独立 data/private-state，避免本机常驻旧 Worker 与测试 Worker 竞争同一数据库运行。
- 将 Skill resource 读取合并到普通 `read_file`；使用 `@skill/` 命名空间映射当前不可变活动 Skill 根目录，删除独立 `read_skill_resource` Schema、处理器和权限分支。
- 用户级目录安装并保留 `pdf`、`playwright` 和 `localrag-skill-probe`。前两项来自 `openai/skills` 的固定提交 `49f948faa9258a0c61caceaf225e179651397431`，探针只允许显式调用和 `read_file`。
- 增加隔离真实模型验收脚本；配置和凭据只进入临时验收进程，不写入结果 Artifact。

删除与取舍：

- 删除独立 Skill resource 工具及重复分页读取代码，没有为 Skill 增加第二套文件缓存。
- 不允许普通绝对路径静默访问用户 Skill 目录；只有活动 Skill 的 `@skill/` 路径可直接读取，其他外部路径仍走原审批规则。
- E2E 不复用本机开发服务或日常数据库，也不增加旧 Skill Schema fallback。

验证：

- Skill 与文件工具行为测试：26 项通过。
- 确定性 Skill 浏览器 E2E：自动和显式调用 1 项通过。
- 完整浏览器 E2E：7 项通过。
- 真实 OpenCode Go `deepseek-v4-flash`：自动激活用户级 `pdf` 成功，目录 0 token、活动正文 714 token；显式探针成功且只执行 1 次 `read_file`，返回 `LOCALRAG_RESOURCE_OK`。
- 最终通过 Artifact：`data/acceptance/skill-live-505eb4a655/result.json`。
- DeepSeek 官方配置因余额不足返回 402，失败记录保留在 `data/acceptance/skill-live-b5341cefd4/result.json`；没有对同一配置做重试。

## 渐进式披露改进：最终清理与全量验收

状态：已完成。

清理内容：

- 删除独立 Skill resource 工具后残留的测试白名单、提示和文档引用。
- 保留公开行为、安全边界、原子激活、预算和真实运行覆盖，没有新增私有辅助函数或静态调用顺序测试。
- 清理被中断的隔离 E2E 状态目录和被最终验收取代的中间真实模型 Artifact。
- 最终工作区无未提交文件，新增 Python、TypeScript 文件均低于 600 行。

最终验证：

- `.\.venv\Scripts\python.exe -m pytest backend\tests -q`：396 项通过，只有 1 条既存 Starlette/httpx 第三方弃用警告。
- `.\.venv\Scripts\python.exe -m ruff check backend scripts`：通过。
- `.\.venv\Scripts\python.exe -m vulture backend\app --min-confidence 80`：通过，无报告。
- `npm test -- --run`：23 个测试文件、89 项通过。
- `npm run build`：通过，仅保留既存的大分块体积警告。
- `npm run lint`、`npm run lint:dead-code`：通过。
- `.\.venv\Scripts\python.exe scripts\run_frontend_e2e.py`：7 项通过。

## Claude Code 格式兼容与用户级安装

状态：已完成。

完成内容：

- `SKILL.md` 校验正式接受 Claude Code、Codex 与 Agent Skills 常用的 `license`、`compatibility` 和 `metadata`，description 上限调整为 1536 字符；名称、UTF-8、正文、大小、路径和未知字段仍严格校验。
- 使用 Anthropic 官方 Skills 仓库中实际安装到 `D:\agent2\.claude\skills` 的 7 个办公 Skill 回归；原先由 `license` 和 250 字符 description 上限造成的无效状态已全部消除。
- `skill-creator` 与 `skill-installer` 改用 Codex 风格的 `name + description + metadata` frontmatter，并在启动时校验后首次写入用户 Skill 目录；运行时不再扫描隐藏的 system Skill 来源。
- 新增受 `skill-installer` 活动状态保护的 `install_skill`，从工作区来源目录原子安装完整 Skill，默认写入用户目录，也支持显式项目范围；安装成功会清除当前项目的同名禁用记录。
- Skill 目录提示改为：用户目标与自动 Skill 的 description 明确匹配时，必须在任何任务工具前先调用 `invoke_skill`。安装器不再排除 `web_search`、`web_fetch` 或 Shell。
- 对以安装、导入、下载或列出 Skill 为明确动作的请求，在创建运行时确定性激活 `skill-installer`；问题复述和故障描述不会误触发。这样安装器正文与权限快照会在第一次模型调用前生效，不再依赖模型先搜索项目目录。
- 运行基础提示只公布当前权限快照中实际可见的工具；修复了隐藏的 `install_skill` 名称泄露，以及通用“先检查仓库”规则覆盖 Skill 渐进披露顺序的问题。
- 打开项目设置时重新请求 Skill 目录；同名 Skill 的 SHA 变化后重新读取详情，避免安装过程中的临时无效状态滞留在 UI。

删除与取舍：

- 删除仓库内作为运行时来源的 `builtin` Skill 扫描路径；随应用发布的两个管理 Skill 仅作为经过校验的用户目录种子。
- 删除管理 Skill 中 LocalRAG 专用的 version、when_to_use 和本地工具白名单声明；新创建 Skill 默认只生成跨产品通用字段。
- 安装不提供静默覆盖、网络供应商回退或第二套 Skill 缓存；目标已存在时明确拒绝。

验证：

- Anthropic 办公 Skill 实盘解析：7 项全部有效。
- 用户目录中的 `skill-creator` 与 `skill-installer` 同时通过 LocalRAG 加载器和 Codex `skill-creator/scripts/quick_validate.py` 校验；Windows 校验进程显式使用 UTF-8，避免官方脚本按系统 GBK 打开中文 Markdown。
- `pytest backend/tests/test_skills.py backend/tests/test_network_settings.py -q`：19 项通过。
- 隔离真实模型验收：自然语言安装请求自动激活用户来源的 `skill-installer` 并调用 `install_skill`；安装结果为用户级、有效、启用。`pdf` 自动激活和 `/localrag-skill-probe` 显式激活均通过，探针资源仅执行 1 次 `read_file`。
- 最终真实验收 Artifact：`data/acceptance/skill-live-8b763dcbf3/result.json`。
- 后端全量：425 项通过、3 项跳过；Ruff 和 vulture 通过。
- 前端全量：23 个测试文件、91 项通过；生产构建、ESLint 和 dead-code 检查通过，仅保留既存分块体积警告。

## Skill 管理交互、卸载与创建调用

状态：已完成。

完成内容：

- 增加 `DELETE /projects/{id}/skills/{name}?expected_sha256=...`。卸载按运行时实际来源定位用户或项目目录，同时校验 SHA、目录名和直接父目录；项目 Skill 只影响当前项目，用户 Skill 从所有项目移除。
- 两个应用管理 Skill 继续以普通用户目录文件展示，但标记为不可卸载，并在每次启动时用已校验的发布版本同步，避免应用升级后旧正文继续生效。
- 无效 Skill 现在保存自身目录而不是集合根目录；因此缺失或损坏的 `SKILL.md` 也可以安全卸载，不存在误删整个 Skills 根目录的风险。
- Skill 左栏改为独立滚动区，状态文字改成紧凑开关；详情开关旁增加卸载按钮和确认对话框，调用方式明确展示为显式、自动或两者。
- `/skill-creator` 和 `/skill-installer` 固定在命令菜单前两项。创建类请求在第一次模型调用前确定性激活 `skill-creator`；creator 与 installer 共用受活动管理 Skill 保护的 `install_skill`。
- `skill-creator` 创建用户级 Skill 时先在工作区准备完整目录，再调用原子安装工具；不再要求一次运行内切换到第二个 Skill。

删除与取舍：

- 删除左栏“启用/禁用”文字徽章和灰色已启用开关样式。
- 不提供覆盖安装、软删除目录、第二套回收站或运行中快照回写；卸载不会改变已经开始的运行。

验证：

- 后端全量 425 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量 23 个测试文件、93 项通过；构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器全量 8 项通过，覆盖左栏真实溢出并可滚动、项目 Skill 卸载、管理命令前置、显式 Skill 调用及其他项目流程回归。

## 直接安装、有效文件差异与聊天滚动

状态：已完成。

完成内容：

- `install_skill` 的输入统一为 `source`。安装器现在可直接接收 GitHub 仓库或 `tree` 目录 URL，也继续接受创建器生成的工作区相对目录。
- GitHub 仓库在工作区外的系统临时目录下载和解包；一次扫描、校验并安装其中最多 64 个 Skill。安装过程不再要求先克隆或复制到项目，也不会产生数百条临时工作区改动。
- GitHub 归档限制压缩体积、解压体积和文件数；拒绝路径穿越、链接、设备文件、非 GitHub URL、私网跳转和项目黑名单域名。临时目录在调用完成后立即释放。
- 原始 `WorkspacePatch` 继续作为审计事实保留；运行摘要、撤销入口和文件卡片只聚合本次运行开始到结束的最终有效差异。创建后删除、修改后恢复原 SHA 的路径不再显示。
- 文件卡片区分源码变更和非源码产物，并以每批 50 项分页，避免异常运行一次渲染数百行。
- 聊天主滚动区通过内容尺寸观察同步真实高度；用户主动展开工具详情时暂停跟随，后续内容可正常滚动，并提供“回到底部”按钮。工具详情不再建立第二个纵向滚动容器。
- `/skill-creator` 与 `/skill-installer` 不再置顶；内置命令保持固定顺序，所有可调用 Skill 在其后按名称排序。Skill 列表名称改为常规字重。

删除与取舍：

- 删除管理 Skill 中“先复制到工作区再逐个安装”的流程。
- 删除命令菜单对两个管理 Skill 的静态置顶映射。
- 不删除原始工作区补丁，不用 UI 过滤替代审计数据；只在公开聚合入口排除净零改动。
- 不提供其他代码托管站点适配、供应商回退、隐式重试或覆盖安装。

验证：

- GitHub 仓库、`tree` URL、非法主机、归档路径安全和多 Skill 发现测试通过。
- 工具入口回归确认：显式激活 `skill-installer` 后，单个 GitHub URL 直接安装到用户目录，项目内不生成 `temp-skills`。
- CRLF/工作区撤销相关回归与净零路径聚合测试通过。
- 后端全量 429 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端 23 个测试文件、93 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器 8 项通过，包含真实鼠标滚轮离开底部、出现“回到底部”及精确返回底部的回归。

## 项目清理

- 删除全项目零引用的 `output/playwright` 旧截图、Vite 临时日志和已提交的 `.playwright-cli` 会话快照。
- 删除已被 Chat Runtime 替代、且只剩字节码的 `backend/app/features/agent` 与 `backend/app/features/research` 目录。
- 删除测试、Ruff、TypeScript、Playwright 和 Python 字节码缓存；不删除 `.venv`、`node_modules`、模型缓存、数据目录或当前构建所需依赖。
- 清理 55 个旧日志文件；保留当前 Uvicorn 的 `backend.log`、`backend.error.log`、PID 元数据和模型租约。
- 这些日志、缓存和旧截图为直接删除，不可从工作区恢复；源码删除受 Git 历史保护。

## 内置管理 Skill 与上下文预算精简

状态：已完成。

完成内容：

- `skill-creator` 与 `skill-installer` 改为应用包内的 `system` 来源，直接参与 Skill 目录合并；项目和用户目录中的同名 Skill 不再遮蔽内置版本。
- 内置 Skill 继续通过与普通 Skill 相同的 `SKILL.md` 严格校验、目录展示、显式调用和自动激活链路，但不再复制到用户目录，也不能安装同名副本或卸载。
- 删除旧的用户目录同步模块；本机私有状态目录中的两个历史复制目录已经移除。
- 上下文输出上限固定使用当前模型 Profile 的 `max_output_tokens`，Thinking 只控制供应商推理行为，不再改变输入上限、输出预留或环形统计。
- 删除无运行时消费者的 History soft budget、`PackedContext` 和 `pack_history`，并移除按意图/Thinking 划分输出预算的环境配置。
- RAG Evidence 预算只保留 `fact`、`standard`、`deep` 三类；项目 Agent 不再借用虚假的 `agent` Evidence 桶。
- Context Preview 不再接收 `thinking_effort`。前端默认三项明细严格相加为 `used_tokens`；模型输出、安全和工具启动阈值移入折叠详情，避免把不属于当前输入占用的预留量混入已用分类。

删除内容：

- `backend/app/features/skills/bundled.py` 用户目录复制和特殊名称卸载判断。
- `RAG_CHAT_OUTPUT_BUDGETS`、`RAG_CHAT_HISTORY_SOFT_MAX_TOKENS` 及 Evidence 的 `agent` 桶。
- 只覆盖已废弃 `pack_history` 私有实现的三项测试。

验证记录：

- 后端全量：427 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：23 个测试文件、93 项通过；生产构建、ESLint 与 dead-code 检查通过。
- Context Panel 与 Chat Panel 阶段回归：13 项通过。
- 隔离浏览器 E2E：8 项通过，包含 Skill 查看、切换、显式调用与联网设置回归。
- `.env` 与 `.env.example` 均为 42 个同序字段；剩余字段均映射到当前 Settings 行为。
- 生产构建仅保留既存的大分块体积警告。

## 项目侧栏、Skill 定位与会话归档

状态：已完成。

完成内容：

- 项目文件夹行本身负责展开和收起，不再显示独立展开箭头；删除全局和项目树内重复的“新建任务”入口。
- 项目行悬浮后显示操作菜单与新任务按钮。操作菜单提供项目归档和在系统资源管理器中打开目录；归档后统一进入归档项目页。
- 修复在归档项目页恢复后再次归档时列表不刷新的问题：同路径导航也会按新的路由位置重新读取归档列表。
- 会话从永久删除改为归档。默认列表只返回活动会话，归档记录可通过公开查询恢复；归档会话不能读取、压缩、创建运行或重启历史运行。
- 会话树只保留重命名和归档操作；项目聊天标题栏删除重复的归档项目按钮。
- Skill 详情删除第二个启用开关，保留列表中的唯一开关；详情操作改为在资源管理器中打开 Skill 根目录，并继续保留可卸载 Skill 的卸载入口。
- 项目、Skill 和知识库文档共用同一个系统文件管理器打开服务，不再维护三套平台判断。
- “回到底部”按钮改为在输入框上方水平居中悬浮，桌面和移动端使用同一定位逻辑。

删除内容：

- 对话永久删除 API 与侧栏删除确认流程。
- 项目独立展开图标、全局“新建任务”和项目树内“新建任务”。
- 项目标题栏重复归档状态、Skill 详情重复开关，以及知识库文档打开逻辑中的重复进程启动代码。

验证记录：

- 后端全量：427 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：23 个测试文件、94 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器 E2E：8 项通过，覆盖项目归档/恢复/永久删除、Skill 列表与显式/自动调用、聊天滚动和回到底部。

### 归档会话可见性修复

- 将侧栏“归档项目”入口改为统一的“归档”入口。
- 归档页分为“归档会话”和“归档项目”两部分；归档会话显示标题、所属活动项目和归档时间，并可直接恢复。
- 恢复会话后同步刷新全局会话列表，侧栏立即重新显示，不需要刷新网页。
- 项目归档、恢复和永久删除行为保持不变；项目恢复后，项目中单独归档的会话会出现在归档会话区。
- 前端 95 项测试通过；完整浏览器 E2E 8 项通过，新增“归档会话可见 → 恢复 → 侧栏重新出现”的真实流程。

### 归档操作与紧凑 UI 收尾

完成内容：

- 归档页为独立归档会话增加二次确认的永久删除；后端只接受“活动项目中的已归档会话”，活动会话和归档项目中的会话不会被该入口删除。
- 归档会话后直接进入统一归档页。会话和项目卡片压缩为紧凑行，移动端的操作区单独换行，不再占用大块纵向空间。
- 项目操作菜单改为页面根节点浮层，根据按钮上下剩余空间自动翻转，并在滚动、窗口尺寸变化或点击外部时关闭，消除侧栏顶部和底部裁切。
- “回到底部”成为输入框内部的浮动控制锚点，始终位于输入框上方，不再依赖固定页面偏移。
- 联网供应商的已保存 Key 改为紧凑只读行；只有点击“设置 Key”或“替换 Key”时才出现编辑框，保存或取消后立即回到掩码状态。
- 工作区变更详情只列文本文件；二进制和构建产物仍计数、仍保留完整元数据，但不再逐项展示。路径字体与正文统一，摘要按钮不再显示类似输入框的焦点外框。

删除内容：

- 项目菜单固定向上或向下展开的裁切定位规则。
- 联网 Key 只读输入框及通过键盘输入隐式切换编辑状态的分支。
- 文件变更详情中的二进制元数据行和对应分页计数。

验证记录：

- 后端全量：427 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：23 个测试文件、96 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器验收：项目归档/恢复/会话永久删除 1 项通过；Skill、联网配置、聊天滚动和上下文相关 5 项通过。
- 浏览器布局断言覆盖菜单不越出视口、归档卡片高度不超过 80px，以及“回到底部”按钮位于输入框上方。

### 模型推理耗尽与编辑失败诊断

完成内容：

- 定位最新失败运行：单次调用输入峰值约 77K，未达到 200K 上下文上限；DeepSeek V4 将固定的 16K 输出全部消耗为 reasoning，未返回正文或工具调用。
- 所有对话运行固定使用全局 32K 输出上限，且不随 Profile、Provider、模型名称或 Thinking 强度变化；Provider 适配器和模型配置不再参与上下文预算。
- 模型设置删除可编辑的“最大输出 Token”；一次性迁移把所有对话 Profile 的历史值统一为 32K，避免接口展示与运行行为不一致。
- reasoning-only 达到输出上限时不再直接抛错并丢失收尾机会，而是返回 `output_exhausted`，由已有执行账本执行一次关闭 Thinking 的最终答复；该收尾仍超限时原子失败，不继续重试。
- 系统工具说明要求复杂问题先执行最小只读调用，并在单次输出预算耗尽前返回正文或工具调用。
- `edit_file` 要求 `old_text` 来自携带同一 SHA 的最新读取结果，并采用最小唯一片段；Shell 读取不能代替 `read_file` 获取编辑 SHA。
- 精确匹配或 SHA 校验失败时返回明确的重新读取动作，不增加模糊匹配、自动重试或绕过原子校验。

诊断结果：

- 最新运行中的三次编辑失败均未写入文件：两次为大段旧文本跨越已修改区域导致零匹配，一次为 Shell 读取后继续使用过期 SHA；后续重新读取并使用更小片段后成功。
- 运行在失败前已完成源码修改、构建与 Transformer 测试，因此本次没有回滚或重放用户工作区。

验证记录：

- 后端全量：429 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：23 个测试文件、98 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 数据迁移测试覆盖所有历史对话 Profile 统一为 32K。

### 侧栏运行状态

- 会话列表接口返回当前活动运行状态；活动状态包含排队、运行、等待审批和取消中。
- 侧栏将活动会话的普通消息图标替换为暖橙色旋转图标，不改变会话行布局。
- 创建运行和运行结束时立即刷新状态；用户离开当前会话后，每 5 秒随应用健康检查校准一次，避免图标依赖聊天页事件流。
- 活动运行结束后恢复普通会话图标，归档会话不显示运行状态。

### Office Skill 执行、环境审核与 Memory 收尾

完成内容：

- 增加 `run_skill_script`，只执行当前活动 Skill 的 `@skill/scripts/*.py`；工作区输入使用 `@workspace/`，脚本工作目录位于该运行的 Artifact 目录，不再把一次性脚本和转换产物写入项目。
- Skill 脚本每次执行都进入工具审核，不能保存为会话级永久授权；绝对路径输入仍叠加工作区外读取审核。
- `pip install/uninstall`、`python -m pip install/uninstall` 和 npm 的安装、删除、更新命令即使命中 Shell 允许规则也必须逐次审核。保留现场已经安装的 Python 包，不进行自动回滚。
- Session Memory 没有新增原始工具组时不再因任务结束重复调用模型；更新提示以当前用户目标替换旧目标，新任务不再默认继承上一任务的文件、成果、错误、Artifact 和 Skill。
- Skill 工具白名单同时用于实际工具 Schema、预算统计和缓存前缀哈希，隐藏工具不再造成虚假的缓存失配。
- PowerShell AST 输出按本机编码逐行规范化为 UTF-8；聊天“回到底部”按钮改为圆形箭头并使用平滑滚动。
- 清理最新 Office 读取遗留在 `D:\bz\scripts` 的 `read_pptx.py` 和 `read_doc.py`；后续同类读取不再产生这类工作区文件。

删除内容：

- “任务结束但没有新增工具组”仍生成 Session Memory 的分支。
- 允许包管理环境修改沿用普通 Shell 自动授权或会话授权的路径。
- Skill 脚本先复制到项目再执行的必要性。

验证记录：

- 后端全量：441 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：24 个测试文件、99 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器 E2E：8 项通过。E2E 对话模型上下文由 32K 调整为 64K，以容纳产品固定的 32K 输出与安全预留。

## 通用 Skill 路由与路径条件披露

状态：已完成。

### 完成内容

- 支持 Claude Code 兼容的 `paths` frontmatter。字段可使用 YAML 数组或逗号分隔字符串，最多 32 项；统一使用 `/`，拒绝绝对路径、驱动器路径、NUL、`..` 和重复模式。
- `paths` 从目录记录贯通到不可变运行快照、Skill 列表/详情 API 和项目设置详情。UI 只在存在声明时展示“适用路径”。
- 新增通用 gitignore 风格匹配，支持 `*`、`**`、`?`、根锚定和 `!` 排除模式；没有内置 PDF、DOCX、代码语言或具体目录的扩展名表。
- 运行创建时从用户文本和显式工作区引用提取路径；只有一个可自动调用 Skill 匹配时，才在第一次模型调用前直接激活。多个 Skill 重叠时不按名称、来源或固定优先级强选，继续由目录中的 `description`、`when_to_use` 和 `paths` 让模型判断。
- 未显式引用文件的工作流继续使用语义目录和 `invoke_skill`，不增加独立意图模型或全局工具路由器。
- 普通只读工具执行后不再删除 Skill 目录和 `invoke_skill`。当文件类型或工作流只能在读取、搜索后确认时，模型仍可在编辑或执行前激活相应 Skill。
- 目录只保存名称、描述、适用场景和路径模式；Skill 正文仍仅在激活时从不可变 Blob 注入，保持渐进式披露与审批恢复语义。
- 内置 `skill-creator` 增加 `paths` 编写和检查规则，创建文件型 Skill 时可生成跨 Claude Code 与本项目兼容的条件模式。

### 删除内容

- 删除仅识别 `skill-installer` 和 `skill-creator` 的中英文正则路由及其特例测试。
- 删除“第一个普通工具后必定清空 Skill 目录和调用工具”的状态转换分支。
- 不增加扩展名映射表、第二套正文加载路径、激活重试或冲突时的兜底选择。

### API 与数据变化

- `GET /projects/{id}/skills` 和 `GET /projects/{id}/skills/{name}` 增加 `paths: string[]`。
- `SkillCatalogSnapshot` 增加有界 `paths` 元数据；正文、Handoff 和 Receipt 不复制该 Skill 的完整内容。
- 没有数据库迁移：`paths` 属于每次扫描产生的目录元数据，并随运行 JSON 快照冻结。

### 阶段验证

- `pytest backend/tests/test_skills.py -q`：19 项通过。
- Skill 运行时、生命周期和测试文件 Ruff：通过。
- `ProjectSettingsDrawer` 与 `ChatPanel` 前端聚焦测试：12 项通过。
- 覆盖 Claude Code 字符串/数组格式、路径逃逸拒绝、Windows 路径、唯一匹配自动激活、重叠匹配交给语义选择、只读工具后仍可激活以及 UI 路径展示。

### 最终验收

- 后端全量：465 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：23 个测试文件、97 项通过；生产构建、ESLint 与 dead-code 检查通过。
- 隔离浏览器 E2E：8 项通过。Skill 场景在同一真实项目中分别验证：
  - `description` 语义匹配后由模型自动调用 `review`；
  - 用户消息包含 `reports/candidate.pdf` 时，在第一次模型调用前确定性激活声明 `**/*.pdf` 的 `document-reader`；
  - `/review` 显式调用；
  - 三条路径均只在激活后注入正文，移除目录与 `invoke_skill`，并按 Skill 工具声明收紧到 `read_file`。
- 验收期间修正联网设置 E2E：统一下拉框已经从原生 `select` 改为 `listbox`，测试改为按当前可访问性角色选择“深入/严格”，并使用现行“保存设置”入口。

## Skill 正文注入与工具路径收尾

状态：已完成。

### 完成内容

- 对照 Claude Code 的渐进式披露实现：运行开始只向模型提供有界目录；Skill 激活后由运行时加载冻结 SHA 对应的完整 `SKILL.md`，不要求模型自行读取入口文件。
- 显式 `/skill-name` 与唯一 `paths` 匹配继续在第一次模型调用前以 system 消息注入，保证首轮即可遵循工作流。
- 模型调用 `invoke_skill` 时不再删除 Skill 目录或重写固定 system 前缀；正文改为紧跟 Tool Result 的内部 user 消息，保留已有长前缀并减少无意义的缓存失效。
- 工具组新增单一的 `internal_messages` 槽。checkpoint、上下文 token 统计、Tail 序列化和 Receipt 压缩均保留该消息；正文不进入普通 Tool Result，也不会被压缩成空洞收据。
- 自动激活后同时统计目录与活动 Skill token；显式首轮激活仍只统计活动 Skill，保持预算分类与真实请求一致。
- `read_file("@skill/")` 现在明确要求具体附属文件；Shell 在执行前拒绝未加引号的 `@skill/`、`@workspace/` 虚拟路径，并说明应使用 `read_file` 或 `run_skill_script`。
- 激活提示明确 `SKILL.md` 已经注入，只在正文引用具体附属资源时继续读取，避免重复扫描 Skill 根目录。

### 删除内容

- 删除模型自动激活时移除目录、重建固定 system 消息列表的 `_without_catalog` 和 `_with_active_message` 路径。
- 不增加 PDF 特例、第二套正文加载器、失败重试或把 Skill 正文塞入普通 Tool Result 的兼容分支。

### 验证记录

- Skill、Tail、Memory、PowerShell 聚焦回归：54 项通过。
- 后端全量：467 项通过、3 项跳过。
- Ruff、Vulture 与 `git diff --check`：通过。
- 覆盖自动激活消息顺序、固定目录保留、checkpoint 往返、Receipt 压缩正文保留、显式首轮激活、Skill 根目录误读和 Shell 虚拟路径误用。
