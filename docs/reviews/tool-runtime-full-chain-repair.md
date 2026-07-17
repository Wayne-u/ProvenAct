# Tool Runtime 全链路修复与验收记录

日期：2026-07-17

分支：`codex/light-context-management`

最终远程验收记录：`data/acceptance/20260717T043856Z/result.json`

## 结论

五阶段改造和最终真实业务验收均已完成。最终验收使用已配置的 DeepSeek 远程 Chat Profile（`deepseek-v4-flash`，200K 上下文），没有切换本地 Chat 模型，也没有模型、协议或无快照执行 fallback。临时项目、临时知识库和工作区在结束后全部清理，清理错误为 0。

长任务保留既定轮次和工具预算：C++、Python 和 React 在 `budget_exhausted` 或 `round_limit` 后由新的用户“继续”运行完成，原失败尝试和执行账本均保留。这里的阶段“通过”表示完整业务管线最终交付通过，不会把中间失败运行改写为成功。

## 分阶段交付

### 阶段 1：Shell 路径与 PowerShell 语义

提交：`05270ed fix(shell): repair workspace paths and permission semantics`

- 将构建目录排除与安全敏感路径分开；`build/dist/target/node_modules/.venv` 可由 Shell 使用，但默认不递归搜索。
- Shell policy 切换到版本 2，并拆分 `external_directory_read`、`external_directory_write`。
- 支持安全常量、数组、CMake 路径、`Select-Object` 和 `2>$null`；Windows 下明确拒绝 `/dev/null`、`/workspace` 方言。
- 保持 `.git/.ssh/.aws/.env`、私钥、凭据和权限配置写入为硬边界。

### 阶段 2：审批恢复、循环守卫与审计

提交：`98a4435 fix(runtime): restore approvals and audit tool calls`

- 分离 guard/tool preflight checkpoint，上下文和 Shell plan/policy/参数哈希独立复核。
- Doom-loop 改为连续相同工具名和规范化参数三次才询问；中间工具或修改会重置。
- 工具一经接收即持久化脱敏参数，拒绝、解析失败、取消和异常都有明确终态。
- 完成旧 checkpoint、pending approval、聊天 Shell grant 的一次性切换；已完成历史保留。
- Windows 服务日志和重定向统一为 UTF-8。

### 阶段 3：终止语义、失败上下文与新运行式重试

提交：`a39b99e fix(chat): preserve failed runs and safe context`

- 删除 `model_output_correction` 协议重试；正常正文直接保存，DSML/XML/工具协议泄漏直接失败且不保存正文。
- `budget_exhausted/round_limit/policy_stop` 只生成一次无工具未完成说明，状态仍为 failed。
- 失败和取消运行以投影后的安全执行账本进入后续上下文，不把原始 tool-role 协议带回模型。
- `/restart` 创建新的用户消息、助手消息和运行，并通过 `retry_of_run_id` 保留来源关系。
- 普通“继续”能读取失败目标、动作、改动、退出码和未完成项；记忆仍只吸收成功轮次。

### 阶段 4：运行级快照与事务回退

提交：`a4e7688 feat(runtime): capture and revert workspace mutations`

- ToolRuntime 通过通用 `MutationRecorder` 在修改型工具锁内捕获前后状态，Tool Loop 不依赖项目或数据库。
- 使用项目外 Git object store 保存安全文本；敏感文件、策略文件、构建目录和二进制不进入对象库。
- 新增运行改动查询与事务回退 API；创建、修改、删除文件均按首次前状态恢复。
- 回退前聚合检查当前哈希，任一冲突返回 409 且零修改；失败时回滚整批文件。
- 成功、失败和取消终态均可回退；构建/二进制只记录元数据。

### 阶段 5：全链验收中发现并修复的问题

本报告与阶段 5 代码位于同一提交。

1. `2>&1` 被误判为不透明执行：PowerShell AST 序列化新增重定向类型和流编号，只允许明确的 `2 -> 1` 合并自动通过。
2. `/dev/null` 方言错误异常冒泡：Shell 分析错误现在转为结构化 deny 工具结果，不弹审批，模型可在正常工具循环中改用 `$null`。
3. 显式知识范围提示冲突：原提示同时要求“先知识工具”和“先 inspect_repository”；现与首轮工具白名单保持一致。
4. 混合首批调用误杀有效证据：有合法知识调用时只执行合法知识子集，越序或参数错误的工作区调用记录为 error；完全没有合法知识调用仍直接失败。
5. 无效首轮调用遗留 planned：失败观察现在在终止前持久化，参数和原因可审计。
6. 明确执行请求被模型口头复用历史：系统提示要求本轮实际调用 `shell`，不得以旧结果冒充执行。
7. 结构化记忆分类漂移：未知/失败来源仍拒绝；真实来源但用户/助手角色放错分类的条目在唯一校验点确定性丢弃，不增加第二次模型调用。
8. 记忆错误缺少诊断：Pydantic 错误只输出字段位置和消息，不回显原始对话内容。
9. `tool_loop.py` 超过审查阈值：将首轮知识筛选和工具预算筛选提取到 `tool_call_planning.py`，Tool Loop 回到 500 行，新增模块均低于 500 行。
10. README 仍描述 argv 通用命令和可选代码工作区：已更新为项目工作区、结构化 mention、多知识库挂载和 PowerShell 7 Shell 的真实边界。

## 数据切换与保留规则

- Shell policy v1 不再运行时兼容；无效旧配置会禁用 Shell，需由项目设置保存为 v2。
- 旧活动 checkpoint、pending approval 和聊天 grant 在阶段 2 迁移中清理；已完成运行历史保留展示。
- 运行重试不覆盖旧尝试；失败、审批、工具审计、快照和产物继续属于原 run。
- 最终验收只操作临时项目副本；项目源码、全局知识库和用户现有聊天未被验收脚本修改。

## 自动化与静态门禁

| 门禁 | 结果 |
|---|---|
| Backend pytest | 314 passed，1 个第三方 deprecation warning |
| Ruff | passed |
| Vulture | passed，无输出 |
| Bandit | 20,940 行扫描，0 issue |
| pip-audit | 未发现已知漏洞；本地包及 CUDA `torch/torchvision` 不在 PyPI，工具明确标记为无法审计 |
| Frontend Vitest | 21 files / 83 tests passed |
| ESLint | passed |
| Knip dead-code | passed |
| TypeScript + Vite build | passed |
| Playwright E2E | 1 passed；5 个需要完整业务环境的既有用例按条件 skipped，未记作通过 |
| 远程真实业务验收 | 模型 preflight 通过，5/5 业务管线通过，临时资源清理 0 error |

最终改动后的 Tool Loop 定向回归另有 16 项通过；记忆、审批、PowerShell 和 Chat 定向回归均通过。完整门禁命令与计划一致。

## 远程真实业务结果

模型 Profile：`a1e25c95-b6c4-42c1-9d48-e13f916d964f`

模型：`deepseek-v4-flash`

起止时间：2026-07-17 04:38:56Z ～ 04:46:30Z

总计：502,097 input tokens，17,230 output tokens，104 model calls，117 个计费工具调用。

| 管线 / run | 终态 | input / output | 模型 / 工具调用 | Shell 退出码 |
|---|---:|---:|---:|---|
| C++ `b5701e31-a372-49a2-981f-8d797dce6b58` | failed: budget_exhausted | 67,823 / 1,795 | 12 / 16 | 0,0,0,0,1,0,0 |
| C++ continue `00f01319-1b25-4a9d-b94a-d0ee9e01551f` | succeeded | 44,742 / 1,720 | 10 / 9 | 全部 0 |
| Python `b7bd6481-a458-4496-b6c0-d9a171826a2d` | failed: budget_exhausted | 53,954 / 2,092 | 10 / 16 | 1,0,0 |
| Python continue `210c1163-c092-4197-9e4b-2e3f39eecbe3` | succeeded | 13,319 / 596 | 4 / 4 | 0,0 |
| React `b1ad3294-8284-4f84-9cae-f35dd8016beb` | failed: budget_exhausted | 67,656 / 2,145 | 12 / 16 | 0,0,0,1,0,1 |
| React continue 1 `5e199156-9716-4028-b882-a6d2f350e384` | failed: round_limit | 110,864 / 1,943 | 13 / 15 | 1,0,0,0,0 |
| React continue 2 `f8c4e11b-39ae-4324-a274-572dd14bc4a4` | succeeded | 56,790 / 1,372 | 8 / 11 | 全部 0 |
| 外部读/写、grant、reject、方言 5 runs | succeeded | 22,919 / 499 | 10 / 5 | 执行命令均 0；reject/方言未执行 |
| 双库 + 代码 `17c85373-17c3-414a-80ce-30130d41f583` | succeeded | 10,656 / 1,263 | 3 / 5 | 无 Shell |
| 取消 `d56036ac-10d6-4f99-a459-d2e13156b457` | canceled，可回退 | 0 / 0 | 0 / 0 | 进程启动后取消 |
| restart `63ff9460-8444-4afa-8370-74ea28903592` | canceled，可回退 | 0 / 0 | 0 / 0 | 新 run，关联旧尝试 |
| 失败后继续 `b1661910-83e3-4095-bad1-83e1eed52b98` | succeeded | 8,501 / 379 | 2 / 2 | 读取不存在路径返回 1 后纠正 |
| Deep Research `235d5c15-8303-4c13-b4f5-162f3e1bf5ae` | succeeded | 44,873 / 3,426 | 20 / 18 | 无 Shell / apply_patch |

C++ 业务产物：

- input：2,048 bytes，SHA-256 `10fc3c51a152e90e5b90319b601d92ccf37290ef53c35ff92507687d8a911a08`
- encoded：SHA-256 `ab8a52951be66e9a5ab41817cb3511c5ed3cfc6e564cfe3fd2f1258572da6669`
- decoded：SHA-256 `10fc3c51a152e90e5b90319b601d92ccf37290ef53c35ff92507687d8a911a08`，与 input 逐字节一致

Python 在模型完成后由验收进程独立复跑 pytest 成功，并按 run 逆序回退后确认恢复初始失败。React 由验收进程独立复跑 Vitest、ESLint、TypeScript build 和 Playwright，四项退出码均为 0。完整工具日志已复制到 `data/acceptance/20260717T043856Z/run-artifacts/`。

## 已知限制

- 多会话同时修改同一项目的完整并行语义未纳入本次；继续使用工作区锁和回退哈希冲突保护。
- Shell 信任项目代码，不是 OS 沙箱；仅支持 PowerShell 7 前台、非交互命令，不支持 TTY、持续 stdin 或后台服务。
- 构建目录和二进制只记录元数据，不参与回退；源码和安全文本配置才进入对象库。
- 长周期任务可能在固定预算处结束为 failed，需要用户发起“继续”；系统不会自动提高额度或把未完成运行改成成功。
- 记忆 JSON 语法错误、未知来源、重复条目或超预算仍直接失败，不做模型重试；只对可验证真实来源的角色分类漂移做确定性丢弃。
- Deep Research 保持只读，不注册 Shell 或 apply_patch；RAG 不可用时 Chat 工作区工具仍可用。
