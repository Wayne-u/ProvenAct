# 联网工具实施记录

基线分支：`codex/light-context-management`

## 第一阶段：共享网络安全与配置体系

已完成：

- 全局保存 Tavily/Brave 启用状态和 Keyring 凭据引用。
- 项目保存联网开关、搜索策略和域名黑名单。
- 复用一套公网 URL、DNS、重定向、MIME 和响应大小校验。
- 全局供应商设置与项目联网设置使用公开 API。
- “模型设置”已收拢为“供应商设置”，包含“模型 / 联网”页签。
- 项目设置新增“联网”页签；设置使用 SHA-256 做冲突检测。

API 与数据结构：

- 新增 `NetworkProviderConfig`、`ProjectNetworkSettings`。
- 新增 `GET/PUT /network/providers` 和 `GET/PUT /projects/{id}/network`。
- API Key 只写入 Keyring，接口只返回 `configured`。

删除和修复：

- 删除 `features/rag/web_sources.py`，知识库网页导入改用共享下载器。
- 模型和联网凭据共用 `core/credentials.py`。
- 修复 IPv4 字面量可被错误接受为项目黑名单域名的问题。

验证：

- Ruff 通过。
- 后端联网、API 和项目相关测试：16 项通过。
- 前端设置页和应用导航测试：21 项通过。
- 前端构建与 ESLint 通过。

剩余：

- `web_fetch`、PDF Artifact 和抓取轨迹将在第三阶段实现。

## 第二阶段：搜索供应商与运行时

已完成：

- 定义供应商无关的搜索请求、结果与错误契约。
- 完整实现 Tavily 和 Brave；项目模式、安全搜索、时间范围和域名限制均映射到供应商参数。
- 新增 `web_search`，结果提供 Web 引用并受现有 8K 单工具可见上限控制。
- 新增供应商连接测试 API 和 UI 状态。
- 运行创建时冻结项目联网策略、供应商、凭据引用和策略哈希。
- 创建、上下文预览、压缩估算、Skill 权限过滤、checkpoint 恢复和 Fork 使用一致的工具集合。

API 与数据结构：

- `ConversationRun` 新增 `network_provider`、`network_snapshot_json`、`network_policy_hash`。
- 新增 `POST /network/providers/{provider}/test`。
- `ToolCapability` 新增 `network_read`。
- 引用类型新增 `web`，使用规范化 URL、内容哈希和 locator 去重。

删除和修复：

- 供应商结果在适配器边界统一，不把 Tavily/Brave 私有结构带入工具运行时。
- 不实现供应商回退或隐式重试。
- 修复供应商返回畸形端口 URL 时整个搜索调用会异常的问题，现改为跳过该无效结果。
- Web 链接统一使用 `noopener noreferrer`。

验证：

- Ruff 通过。
- 供应商契约、搜索工具、快照、Skill、压缩和迁移相关后端测试：50 项通过。
- 前端供应商、Web 引用和项目设置相关测试：19 项通过。
- 前端构建与 ESLint 通过。
