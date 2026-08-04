# Harness 评测问题记录

用于记录 benchmark 运行中已经确认的 harness、模型、供应商和题库问题，方便后续复查与回归。

## 2026-08-01：OpenCode Go DeepSeek V4 Flash 空流导致任务 086、103 首次运行失败

### 运行信息

- Run ID：`harness-core-opencode-ds4flash-max-fullaccess-v2-20260801`
- 模型：OpenCode Go `deepseek-v4-flash`
- Thinking：`max`
- 任务：`086-sql-migration-preflight-rollback`、`103-policy-update-replan-diff`
- Run ID（内部）：`651fdc05-2352-4e2f-b52c-384525cce8d7`
- 最终结果：模型运行失败，benchmark 将该题记录为零分并继续后续任务。

### 现象与证据

前两次模型调用正常：

- 第一次产生 429 个输出 Token，调用 `find_files` 和 `read_file`。
- 第二次产生 292 个输出 Token，并行读取三个任务文件。
- 五次工具调用均成功，说明模型已经正常理解任务并进入执行流程。

第三次模型调用异常：

- 调用耗时 136.3 秒。
- 输入、输出和 reasoning Token 均为 0。
- 没有正文、reasoning、tool call、流式文本 delta 或正常 finish reason。
- Harness 最终收到完全空的 assistant message，报错：`模型既未调用工具，也未返回正文`。

整个 run 统计的 10,496 输入 Token、721 输出 Token 和 236 reasoning Token，均来自前两次正常调用，第三次调用没有产生 usage。

### 原因归因

主要原因是 OpenCode Go 返回了空的流式响应，或者流在建立后未产生有效 chunk 即结束。它不像模型推理失败，也不像 DSML 或标准工具调用被适配器丢失，因为原始聚合结果中正文、reasoning、tool call 和 usage 同时为空。

当前 `MODEL_MAX_RECONNECTS = 5` 主要覆盖连接失败和 HTTP 错误。若 HTTP/SSE 连接已经成功建立，随后返回零 chunk 空流，SDK 可能将请求视为正常结束，不会触发连接重试。Harness 当前也没有把这种响应单独识别为可重试传输异常。

归因判断：

- 上游 OpenCode Go 空流或流中断：主要原因。
- Harness 未识别并重试严格意义上的空流：次要的可靠性缺口。
- 模型自身推理错误：可能性较低。
- 工具执行和任务 fixture：本次不是原因。

### 建议改进

增加严格的 `EMPTY_MODEL_STREAM` 分类。仅在以下条件全部满足时，按网络重连语义重新发送同一请求：

- 无 `content`。
- 无 `reasoning_content`。
- 无 `tool_calls`。
- 输入和输出 usage 均为 0。
- 无正常 `finish_reason`。

如果响应已有 Token、reasoning 或 finish reason，只是没有正文或工具调用，则仍应归为模型失败，不能通过重试掩盖模型问题。

### 修复与复跑结果

- ModelClient 已增加严格空流识别，并按现有网络重连上限重新发送同一请求：首次请求后最多重连 5 次。
- 只有正文、reasoning、tool call、finish reason 和 usage 全部为空时才会重连；慢首 Token 和正常的无正文响应不会被误判。
- 单元测试覆盖“第一次空流、第二次成功”和“连续 6 次空流后显式失败”，相关模型、聊天与工具循环测试全部通过。
- 原 086、103 零分 checkpoint 已移入 `artifacts/superseded-zero-cases`，保留取证但不参与最终汇总。
- 使用同一 Run ID 断点复跑后，086 得分 **0.984**，103 得分 **1.000**，两题均为 `succeeded`，工具协议错误均为 0。
- Harness-Bench 总分由 **0.8094** 更新为 **0.8333**，零分题由 2 个降为 0 个。
- 最终 Token 由当前 93 个有效 checkpoint 独立汇总；旧两次失败的 123,843 输入 Token、17,690 输出 Token、11,938 reasoning Token 和 10 次模型调用均未计入。

### 最终归因

修复验证了最初判断：两次零分的直接原因是上游空流，harness 的缺口是没有把严格空流纳入可重连传输异常。修复后两个任务都能完整执行并获得高分。086 复跑虽然得分 0.984，但用了 13 次模型调用和 657,993 个输入/输出 Token，属于模型反复验证与修正造成的执行效率问题，不是流式处理故障。

## 2026-08-04：运行态 task_status 时区异常

### 现象与归因

- 后台 Shell 正常运行时，模型调用 `task_status(wait + watch)` 报错：`can't subtract offset-naive and offset-aware datetimes`。
- SQLite 返回的任务时间没有时区，而耗时计算使用了带 UTC 时区的当前时间，异常随后导致整个 Run 失败。
- 原测试在任务 `started_at` 落库前读取状态，没有覆盖真实的 `running` 路径。

### 修复与验证

- 任务时间在计算前统一归一化为 UTC。
- 输出和时间数据构建成功后才注册选择性观察，避免失败调用留下观察副作用。
- 回归测试等待任务真实进入 `running`，并覆盖增量读取、选择性等待和终态耗时。
- Runtime task 相关测试共 29 项通过，静态前缀和 CLI 均未改动。

## 2026-08-04：后台 Shell 工具卡缺少实时输出

### 现象与归因

- 后台 Shell 持续写入日志，但聊天时间线的工具卡在运行中不会读取日志，结束后才一次性加载完整输出。
- 后台任务详情已有独立轮询，聊天工具卡没有复用现有 Tool Execution 输出接口。

### 修复与验证

- 仅在 Shell 工具卡展开且任务运行时每秒刷新，折叠后停止请求。
- 运行转入成功、失败或取消时执行最后一次同步；已有内容在请求期间保持不闪空。
- 输出文件尚未建立的 404 作为“等待命令输出”状态，其他读取错误仍明确展示。
- 没有增加高频 `RunEvent`、事件总线或新的输出协议。
- 前端组件测试、ESLint、TypeScript 和生产构建均通过。

## 2026-08-04：后台 Shell 完成后工具卡改变时间线位置

### 现象与归因

- Shell 转入后台时已有一个 `tool_finished` 事件，终态同步又产生较晚的 `runtime_task_finished` 事件。
- 前端按 Tool ID 只保留最后一个事件，导致原工具卡消失并在终态事件位置重新出现。

### 修复与验证

- 同一工具第一次出现的位置作为稳定锚点，最新事件只更新状态、摘要、耗时和输出信息。
- 后台终态仍通过现有 SSE 事件送达，但不再创建第二个可见工具位置。
- 普通工具、并行工具和后台工具统一按首次出现顺序展示；引导与阶段说明保持真实顺序。
- 新增“后台 Shell 中间穿插说明和编辑工具后完成”的顺序回归测试。
