# Actual Budget 全栈长程设计 Benchmark

该流程在 `D:\my-rag` 之外创建 Actual Budget `v26.7.0`
（`111ea5f71ce97105376bd1472f2e1f3fa22139ad`）的三个隔离 worktree，通过真实
API 分别运行 `frontend-design`、`brand-guidelines` 和 `theme-factory`。
主样本固定使用 `opencode_go/deepseek-v4-flash` 的 200K Profile，并在每轮使用
`high` thinking effort；L3 判定读取每次
Generation 自身的 trigger 与 target，不使用写死的 token 水位。

每个 Suite 都先运行独立、只读且不可变的 Plan Run；Plan 成功后，运行器显式把
Conversation 切回 Default，再提交实施消息。设计能力通过 Run 元数据激活，用户消息只描述
产品目标、约束和验收，不包含 Skill 名、工具名、参数 Schema、并发指令或能力清单。

## 运行

```powershell
python benchmarks/actual_budget/run.py prepare
python benchmarks/actual_budget/run.py run --run-id <id> --suite main
python benchmarks/actual_budget/run.py run --run-id <id> --suite brand
python benchmarks/actual_budget/run.py run --run-id <id> --suite theme
python benchmarks/actual_budget/run.py report --run-id <id>
```

`resume` 会从已持久化的 pending Run 继续，不重复提交 Prompt。`all` 依次执行准备、
三个 Suite 和报告。首次 `report` 执行独立验证，后续人工评分复用已保存的验证结果；
只有需要主动重跑测试和构建时才添加 `--revalidate`。外部运行目录默认保留；确认不再需要
原始 clone、日志、截图和证据后，才执行：

```powershell
python benchmarks/actual_budget/run.py cleanup --run-id <id>
```

供应商在长 Run 中经客户端内部重试后仍返回 HTTP 500 时，运行器只重启当前逻辑 Plan
或实施轮次，最多额外三次，并记录每个失败段和重启链。其他状态码、工具错误、超时和权限
拒绝均不重试，也不更换模型或供应商。

外部运行产物较大时，可为每条命令显式增加
`--benchmark-base D:\LocalRAG\benchmarks\actual-budget`。该路径必须以
`benchmarks\actual-budget` 结尾；同一 Run 的 `prepare/run/resume/report/cleanup`
必须使用同一个值。Yarn、Corepack、npm、Playwright 浏览器和进程临时目录会固定在该
base 下的 `_cache`，不会写入系统盘的用户级依赖缓存。
Yarn 使用共享 global cache 和 `hardlinks-global` node-modules 模式；三个 worktree 保持逻辑
隔离，但相同依赖文件不再物理复制三份。prepare 若在 manifest 写入前被网络中断，可以用
同一个 run-id 继续；恢复前会严格复核固定 SHA、worktree HEAD 和 AGENTS.md 摘要。
prepare 本身不再安装三个 Suite；`run/resume --suite` 只在该 Suite 第一次执行前安装其
依赖。主任务完成前不会提前物化 brand/theme 的 node_modules。
main 的 Chromium 下载与只读 Plan Run 并行；只有 Plan 成功并准备切换到 Default 时才等待
下载结果。下载失败不会丢弃 Plan，下一次 resume 只重试未完成的浏览器步骤。

人工视觉评分使用五个整数：信息层级 `/5`、响应式密度 `/5`、状态反馈 `/4`、产品契合
`/3`、主题一致性 `/3`。

```powershell
python benchmarks/actual_budget/run.py report --run-id <id> `
  --manual-scores 5,5,4,3,3
```

## 判定

- 两次自动 L3 是理想样本，三次允许通过，超过三次判上下文效率失败。
- 少于两次且产品工作已经完成时标记 `inconclusive_length`，不通过无意义工作增加上下文。
- 每次 L3 必须在自身 `trigger_tokens` 后发生，并低于 `target_tokens`。
- 同一长程样本必须保持一个稳定 prefix、epoch 内输入单调增长且无 Session Memory 调用。
- Plan 前后 Git 状态和 WorkspacePatch 必须完全一致，后续 Run 必须是 Default 快照。
- Plan/Default 必须保持同一个 v4 工具 Schema；主样本至少观察到一个真实并发工具批次。
- 本地仓库任务不得发起无关 Web 调用，不得出现参数、未读资源、虚假任务句柄或无进展错误。
- 主样本必须观察到 PowerShell 7.6.3、超过 25 秒的普通前台命令转为 `waiting_task` 并在
  `shell_join` 完成后恢复；常驻页面服务如果由模型按产品目标自然启动则单独记录，但不通过
  用户 Prompt 指示后台工具行为。
- 主样本必须同时包含桌面客户端、loot-core 预算服务、core 测试和 UI/E2E 测试。
- 机器分至少 65/80、人工分至少 15/20、总分至少 82，且所有硬门槛与两个辅助 Skill
  均通过，才判定整体通过。

原始证据默认保存在
`%LOCALAPPDATA%\LocalRAG\benchmarks\actual-budget\<run-id>`，也可通过上述参数整体迁移；
仓库中
只写入不含用户路径、密钥、环境变量和原始工具输出的 Markdown/JSON 报告。
