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

## 第三阶段：安全抓取、Artifact 与 Web 证据

已完成：

- 新增 `web_fetch`，只发送无认证 HTTP/HTTPS GET，并沿用运行开始时冻结的项目联网策略。
- 每次请求与重定向都会重新校验协议、认证信息、DNS 全部地址、项目黑名单和受保护网段。
- 支持 HTML/XHTML、Markdown、纯文本、JSON 和 PDF；HTML 提取正文并保留列表、代码块和表格。
- 带文本层 PDF 按页提取；扫描 PDF 保存原始二进制 Artifact，并明确提示导入知识库 OCR。
- 长正文保存完整 JSON Artifact，模型首次只接收约 6K token 的目标相关摘录。
- `read_tool_output` 对二进制 Artifact 明确拒绝文本解码，Artifact 下载接口保留 MIME 和原始字节。
- `web_search` 与 `web_fetch` 使用资源感知 Receipt；压缩状态保留 URL、内容哈希和 Execution ID，不保留网页正文。
- 运行轨迹使用不同的搜索/网页图标，只展示紧凑字段、Web 引用和 Artifact 入口。

API 与数据结构：

- `ToolResult` 新增 `artifact_media_type`。
- `ToolExecutionRead` 新增 `artifact_available`、`artifact_media_type` 和 `artifact_byte_count`。
- Artifact 持久化服务增加受限的二进制 PDF 写入能力，继续复用同一存储与注册路径。

删除和修复：

- HTML 主内容解析不再保留脚本、导航、页眉页脚、侧栏和表单，也不重复提取列表或表格内段落。
- 删除二进制 Artifact 的隐式 UTF-8 解码路径。
- PDF 页面、文本页和文档句柄使用后立即关闭。
- 修复 Content-Length 超限异常因继承关系被误报成“Content-Length 无效”的问题。
- 未增加隐藏模型调用、供应商回退、请求重试或第二套 Artifact 路径。

验证：

- 联网、抓取、Artifact、上下文、Skill、压缩与知识库导入相关后端测试：70 项通过。
- 额外覆盖多地址 DNS、私网重定向、声明/流式大小限制、敏感 URL、长网页和扫描 PDF。
- 前端运行轨迹测试：11 项通过。
- 前端构建与 ESLint 通过。

剩余：

- 最终阶段执行后端/前端全量测试、dead-code 检查和可运行的 E2E，并清理本次子系统中的低价值测试与死代码。
