# Actual Budget 全栈长程设计 Benchmark

该流程在 `D:\my-rag` 之外创建 Actual Budget `v26.7.0`
（`111ea5f71ce97105376bd1472f2e1f3fa22139ad`）的三个隔离 worktree，通过真实
API 分别运行 `frontend-design`、`brand-guidelines` 和 `theme-factory`。
主样本固定使用 `opencode_go/deepseek-v4-flash` 的 200K Profile，并在每轮使用
`high` thinking effort；L3 判定读取每次
Generation 自身的 trigger 与 target，不使用写死的 token 水位。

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

供应商在长 Run 中经客户端重试后仍返回 500 时，只有人工确认后才能执行一次：

```powershell
python benchmarks/actual_budget/run.py resume --run-id <id> --suite main `
  --allow-provider-restart
```

该开关每个 Suite 最多使用一次，并记录失败段；默认 `run`/`resume` 不会自动重试。

外部运行产物较大时，可为每条命令显式增加
`--benchmark-base D:\LocalRAG\benchmarks\actual-budget`。该路径必须以
`benchmarks\actual-budget` 结尾；同一 Run 的 `prepare/run/resume/report/cleanup`
必须使用同一个值。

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
- 主样本必须同时包含桌面客户端、loot-core 预算服务、core 测试和 UI/E2E 测试。
- 机器分至少 65/80、人工分至少 15/20、总分至少 82，且所有硬门槛与两个辅助 Skill
  均通过，才判定整体通过。

原始证据默认保存在
`%LOCALAPPDATA%\LocalRAG\benchmarks\actual-budget\<run-id>`，也可通过上述参数整体迁移；
仓库中
只写入不含用户路径、密钥、环境变量和原始工具输出的 Markdown/JSON 报告。
