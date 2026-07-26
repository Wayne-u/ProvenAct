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

- 供应商连接测试随第二阶段真实适配器实现。
- `web_search`、运行快照和 Web 引用将在第二阶段实现。
