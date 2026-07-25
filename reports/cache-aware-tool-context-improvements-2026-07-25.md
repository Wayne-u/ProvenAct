# 工具上下文与缓存机制改进记录

## 目标与决策

- 主 Agent 稳态缓存命中率目标不低于 95%。
- UI 仅展示主 Agent 的缓存命中率；所有模型调用总量继续保留用于兼容和诊断。
- Session Memory 继续使用当前模型，但降低触发频率。
- 工具上下文按实际上下文压力压缩，不再按固定调用次数裁剪。

## 步骤 1：主 Agent 缓存指标与诊断

提交标题：`feat: report main-agent cache efficiency`

完成内容：

- 上下文预算 API 增加主 Agent 输入和缓存输入 token 字段。
- UI 的缓存命中率改为仅使用 `tool_decision` 调用。
- 缓存断点只和相同 provider、model、purpose 的前一次调用比较。
- 稳定前缀哈希忽略首条静态系统指令之后的动态状态、Handoff 和收尾指令。

删除内容：

- 删除 UI 使用所有辅助模型调用总量计算缓存率的逻辑。
- 删除跨 purpose 比较缓存前缀的诊断逻辑。

验证结果：

- 后端定向测试：13 项通过。
- 前端定向测试：10 项通过。
- Ruff、Ruff format check、Vulture、ESLint、Knip 和 `git diff --check` 通过。
- 前端生产构建通过；仅保留项目原有的大 chunk 提示。

## 步骤 2：低频 Session Memory

提交标题：`fix: stop redundant session memory refreshes`

完成内容：

- 自然同步在新增工具上下文达到 12K token 或 8 个工具事件时触发。
- 任务结束仍执行一次包含最终回答的强制同步。
- Memory 工具改用静态 schema；Handoff 边界和 Artifact 外键由服务端校验。
- Handoff 边界使同一批工具组后续同步直接跳过，不再重复调用模型。

删除内容：

- 删除 L1 压缩触发后再次强制调用 Session Memory 的分支。
- 删除动态写入 `const`、`enum` 和 `maxItems` 的 schema 生成逻辑。
- 删除不再使用的微压缩触发函数导入。

验证结果：

- Session Memory 与聊天集成测试：29 项通过。
- Ruff、Ruff format check、Vulture 和 `git diff --check` 通过。
- 已确认 `needs_l1`、动态 Memory schema 生成函数及对应约束注入无残留。

## 步骤 3：跨轮工具上下文投影

提交标题：`fix: avoid replaying covered tool context`

完成内容：

- 历史 Tail 只保留 Handoff 边界之后的组和最近 5 组。
- 最新历史轮始终依据当前 Run 的 Handoff/Tail 重建，不复用可能过期的 generation projection。
- Memory 提交清理和历史读取共用同一个 Tail 投影函数。
- 系统消息固定为基础与工具规则在前，状态、rollup 和本轮范围在后。

删除内容：

- 删除 Memory 模块内重复的 Tail 保留实现。
- 删除历史模块直接展开完整 Tail 的路径。
- 删除历史轮中分别拼接 Tail 和 Handoff 的重复流程。

验证结果：

- 历史、Memory、聊天、分代压缩与 Tail 测试：58 项通过。
- 55 个已被 Handoff 覆盖的 Tail 组只投影最近 5 组。
- Ruff、Ruff format check、Vulture 和 `git diff --check` 通过。
- 已确认完整 Tail 展开和重复 Tail 保留函数无残留。

## 步骤 4：缓存优先的压力压缩

提交标题：`feat: make tool compaction cache aware`

完成内容：

- 工具上下文在模型输入达到 60% 时允许软压缩，85% 时强制压缩，目标为 35%。
- 软压缩实际节省不足 20% 时保持原上下文，避免无收益地破坏缓存前缀。
- 软阶段按时间顺序压缩最旧的未保护组；强制阶段才处理最近 5 组、未验证编辑和未解决错误。
- 压缩事件记录触发原因、总输入前后值、四个 token 阈值以及压缩和保护组数。
- 只有结构化 receipt 后仍超过模型真实输入硬上限时才抛出 `tool_context_exhausted`。

删除内容：

- 删除 32K token 和 12 次调用的固定触发逻辑。
- 删除固定 20K 目标、12K 最小节省配置及旧环境变量。
- 删除基于 context key 优先打散压缩顺序的逻辑和旧微压缩触发函数。

验证结果：

- 比例压缩、工具运行、Memory 与历史定向测试：61 项通过。
- 64 次小输出工具调用回放未按调用次数触发压缩，满足不超过 2 次的验收要求。
- 全仓后端测试：382 项通过；Ruff、Ruff format check、Vulture 和 `git diff --check` 通过。
- 全仓前端测试：22 个文件、78 项通过；ESLint、Knip 和生产构建通过。
- 后端已重启；`/api/health` 返回 `status=ok`、数据库正常，RAG 按配置保持关闭。
- 前端构建仅保留项目原有的大 chunk 提示；后端仅保留依赖库已有的 Starlette 弃用提示。

## 步骤 5：自动审核安全 Shell 子命令

提交标题：`feat: auto review safe shell subcommands`

完成内容：

- PowerShell AST 为每个子命令记录 `control_flow`、动态参数、动态命令、内联解释器、编码命令和动态重定向等审核原因。
- 唯一风险来源为静态 `if`、`foreach`、`try` 等控制结构时自动通过审核，不再因为控制结构逐个请求用户批准。
- 顶层单次常量赋值会在命令前安全展开，使 `$pattern = 'cache'; rg $pattern` 等常见诊断命令可以完成静态路径和参数审核。
- 自动审核仍服从项目 `allow/ask/deny` 规则；外部目录、敏感路径、动态参数和解释器源码继续走原有批准或拒绝流程。
- 审核原因随 Shell preflight 计划持久化；诊断元数据不进入执行计划哈希，旧的待恢复 Shell 计划继续通过校验。

删除内容：

- 删除独立持久化的 `auto_reviewed` 布尔字段，改为从审核原因和既有 `opaque` 状态推导，避免重复状态。
- 将常量赋值限制收敛为“仅顶层单次静态赋值”，删除重复维护控制结构类型列表的需要。
- 未增加模型审核调用、宽泛命令白名单、fallback 或额外数据库状态。

验证结果：

- PowerShell 分析器与 Shell 权限定向测试：30 项通过。
- 审批恢复、策略、工具运行、循环保护和工作区测试：71 项通过。
- 全仓后端测试：385 项通过；Ruff、Vulture、修改文件格式检查和 `git diff --check` 通过。
- 已验证静态控制流不再触发 Shell 批准，自定义 `ask` 规则仍会触发批准，常量解析后的外部路径仍请求外部目录授权。
- 服务已重启，`/api/health` 返回 `status=ok`、数据库正常。

## 步骤 6：PowerShell 7 输出编码与 Mermaid 渲染

提交标题：`fix: normalize pwsh output and mermaid styles`

完成内容：

- Windows Shell 执行使用系统原生编码识别原生命令输出，并逐行保留有效 UTF-8 或转换本地编码，统一向流式事件、输出尾部和日志写入 UTF-8。
- 输出规范化保留跨读取块的未完成字符和行；单行超过 1 MiB 时增量处理，避免无界缓冲。
- Shell 计划和执行继续共用同一个 PowerShell 路径校验；实机确认路径为 `C:\Program Files\PowerShell\7\pwsh.exe`、版本为 7.6.3，测试要求主版本不低于 7。
- `.log` 工具产物显式声明 `text/plain; charset=utf-8`。
- Mermaid 的浅色主题变量补齐节点、分组、文本、边框和连线颜色；生产 CSP 只对样式开放 inline 执行，脚本仍限制为 `script-src 'self'`，以支持 Mermaid 生成的 SVG 样式和定位。
- Mermaid 继续使用 `securityLevel: strict`，并在渲染前移除用户输入中的 `style`、`classDef` 和 `linkStyle`。

删除内容：

- 删除 Mermaid 无效的根级 `darkMode` 配置，统一由 `themeVariables.darkMode` 管理。
- 删除排查过程中验证无效的动态 `themeCSS` 覆盖方案。
- 删除浏览器验收产生的控制台日志、页面快照、截图和临时认证会话，未保留调试分支或 fallback。

验证结果：

- PowerShell、命令执行、工具输出和安全头定向测试：35 项通过。
- 全仓后端测试：387 项通过；Ruff、Vulture 和 `git diff --check` 通过。
- 全仓前端测试：22 个文件、78 项通过；ESLint、Knip 和生产构建通过。
- 混合流回归覆盖同一 stdout 中的 CP936 原生命令中文与 PowerShell 7 UTF-8 中文，结果统一为无乱码 UTF-8。
- 真实浏览器确认 Mermaid 节点、边框、分组和连线恢复浅色主题，SVG 尺寸正常；控制台不再出现 CSP 样式拦截。
- 服务已重启；`/api/health` 返回 200，响应 CSP 包含 `style-src 'self' 'unsafe-inline'`。
- 所有修改文件均少于 600 行；仅保留依赖库已有的 Starlette 弃用提示和前端大 chunk 提示。
