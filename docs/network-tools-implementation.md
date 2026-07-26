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

## 第四阶段：整体验收与测试清理

已完成：

- 增加浏览器 E2E，覆盖 Tavily Key 保存/清除、Key 不回显、供应商启用、项目联网策略和域名标准化。
- 增加 `live` Pytest 标记；仅当 `NETWORK_LIVE_SMOKE=1` 且存在 Tavily/Brave 测试 Key 时才访问真实供应商和稳定 HTTPS 页面。
- 默认测试继续完全使用 MockTransport、注入下载器和本地 E2E 服务，不依赖外部网络。
- 复核本次新增文件职责与长度；`web_content.py` 290 行，`web_fetch.py` 264 行。

测试清理：

- 删除只断言系统 Skill“内置”固定文案的单测；系统 Skill 的真实加载和显示由浏览器 E2E 覆盖。
- 搜索供应商请求/响应继续使用同一组表驱动契约测试。
- SSRF、内容解析、二进制 Artifact、上下文 Receipt 和运行快照测试均从公开入口验证，未增加私有辅助函数断言。
- Ruff、Vulture、ESLint 和 Knip 未发现本次新增死代码。

最终验证：

- 后端：420 项通过；3 项真实联网 smoke 默认跳过。
- Ruff：通过。
- Vulture（80%）：通过。
- 前端 Vitest：91 项通过。
- 前端 TypeScript/Vite 构建：通过。
- ESLint 与 Knip：通过。
- Playwright E2E：8 项通过。

真实联网 smoke：

```powershell
$env:NETWORK_LIVE_SMOKE = "1"
$env:TAVILY_API_KEY = "..."
$env:BRAVE_API_KEY = "..."
.\.venv\Scripts\python.exe -m pytest backend\tests\test_network_live.py -m live
```

已知边界：

- 不执行 JavaScript 页面渲染，不抓取需要登录、Cookie 或自定义 Header 的页面。
- 扫描 PDF 不在工具调用内执行 OCR，只保存可下载 Artifact 并提示导入知识库。
- 不提供供应商 fallback、隐式重试、MCP、浏览器控制或通用 HTTP 请求工具。

## 验收后生命周期修复

- 修复 `logs/backend.pid` 丢失后，本项目遗留 Uvicorn 仍占用 8000、但启动脚本无法安全重启的问题。
- 仅当监听进程的祖先进程同时匹配本项目 `.venv` 可执行文件和完整命令哈希时才回收；普通端口占用仍保持拒绝，不按端口杀进程。
- `start.ps1`、`dev.ps1`、`start-public.ps1` 和 `stop.ps1` 共用同一身份校验路径。
- 现场重放确认旧父子进程树完整退出、新 PID 元数据写回、健康检查通过，并加载当前 Skill Snapshot Schema。
- PowerShell 生命周期测试：13 项通过，其中包含元数据丢失恢复和无关监听进程保护。

## 真实供应商业务验收

使用本机 Keyring 中已配置的 Tavily Key 和默认远程模型，临时启用供应商并创建隔离项目完成真实联网验收。测试结束后供应商开关恢复原值，临时项目、对话和 Artifact 全部删除。

发现并修复：

- Tavily 的 `safe_search=true` 仅对部分企业计划开放，原默认 `moderate` 映射会让普通有效 Key 返回 403。
- 调整为 `strict → true`、`moderate → 使用供应商默认行为`、`off → false`；不增加失败重试或供应商回退。
- 工具已返回 Web evidence 时，模型仍可能在最终回答中漏写 `[E编号]`。通用证据提示和账本答复提示现明确要求：采用 evidence 事实时必须绑定实际引用。

真实结果：

- 供应商连接测试成功，Tavily 延迟约 1.4 秒并返回搜索结果。
- 第一轮“Python 3.14 发布信息”：2 次搜索、2 次抓取均成功；长官方文档生成 132,496 字节 JSON Artifact，最终回答包含 6 条官方 Web 引用。
- 第二轮“最近一个月 Python/PSF 新闻”：2 次新闻搜索、1 次页面抓取成功；该轮暴露并触发了引用约束修复。
- 第三轮“Python 3.14 What's New 长文档”：1 次直接抓取成功；生成 132,496 字节、32,817 token 的完整 Artifact，模型首次只使用有界摘录，最终回答包含 4 条官方引用。
- 三轮结束后的下一次输入上下文为 49,761 token，剩余 128,239；历史工具上下文 41,598、活动工具上下文 0、generation 1，未在低水位提前压缩。
- 修复后额外执行真实“搜索 → 抓取 → 引用”回归，最终回答成功绑定 4 条 Web 引用。

## 默认项目策略调整

- 没有显式保存联网设置的项目现在默认启用联网总开关，搜索和抓取子开关继续默认开启。
- 搜索工具仍要求所选全局供应商已启用并配置 Key；抓取工具继续只依赖项目联网与抓取开关。
- 已显式关闭联网的项目保留其保存值，不被默认值覆盖。

## 联网设置界面与密钥显隐

- 全局联网供应商在宽屏使用等宽双列卡片，窄屏自动单列；卡片内部的 Key、操作和状态占满可用宽度，不再把眼睛按钮定位到输入框外侧。
- 已配置 Key 默认在只读密码框中显示黑点。只有点击输入框内的眼睛才调用 `GET /network/providers/{provider}/api-key` 读取明文；隐藏后恢复密码显示，供应商列表与普通配置响应仍不包含密钥。
- 项目联网设置取消 760px 宽度限制，重组为总开关、搜索参数、搜索/抓取能力和域名策略四个紧凑区块。
- 搜索、抓取、项目联网和供应商开关统一使用暖橙色表示开启，关闭状态保持中性灰；状态不只依靠颜色，仍保留 `role=switch` 与 `aria-checked`。
- 隔离浏览器全量 8 项通过，其中联网场景检查供应商卡同排填满、眼睛位于输入框内部、Key 黑点/明文切换，以及新项目的联网、搜索和抓取默认开关。

## 密钥长度与项目设置细节

- 供应商列表新增 `api_key_length`，只返回 Key 的实际字符数，不返回字符内容；密码框据此绘制等量黑点。
- 已配置 Key 的输入框保持只读，点击或聚焦不会清空掩码。眼睛按钮只负责显示/隐藏，替换操作必须显式进入编辑状态，避免误触后密钥消失。
- Skill 管理列表使用常规字重；Shell 策略编辑区随抽屉剩余高度伸展；域名策略说明列收窄，把主要空间留给域名输入。
- `.env.example` 删除已经被新上下文、Memory、压缩和 Research 实现移除的配置项，补入当前 13K reserve、10K–40K 热 Tail、Memory 触发和 Web Fetch 限制。
- 联网设置浏览器回归验证 Key 的 14 个字符对应 14 个黑点，点击只读输入框不改变掩码，显示再隐藏后仍恢复相同数量。

## Key 直接输入与 E2E 凭据隔离

- 未配置 Key 时输入框直接可编辑，不再要求先点击“设置 Key”。
- 已配置 Key 继续显示等长黑点且点击不清空；直接键入、退格、删除或粘贴会原子进入替换状态，取消后恢复原黑点。
- 浏览器回归覆盖未配置 Key 直接填写、已配置 Key 直接键入替换、取消恢复、明文显示/隐藏和清除。
- 修复 E2E 启动器只隔离数据库却复用生产 Keyring 服务名的问题。每次 E2E 现在使用唯一的 Keyring service namespace，并在结束时清理模型和联网凭据，测试不会再读取、覆盖或删除生产 Key。

验证记录：

- 后端全量：427 项通过、3 项跳过；Ruff 与 vulture 通过。
- 前端全量：94 项通过；构建、ESLint 与 Knip 通过。
- Playwright 全量：8 项通过，其中联网配置场景验证 Key 输入、掩码、项目策略和测试凭据隔离。
