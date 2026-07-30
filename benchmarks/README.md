# LocalRAG Harness Evaluation

这个工程固定并统一运行三套上游评测：

- **Harness-Bench**：106 个官方任务全部进入 `formal`，复用官方 fixtures、hooks 和程序化 oracle，经 LocalRAG 的项目、会话、Run、工具和工作区闭环执行。
- **OctoBench**：`Skill`、`AGENTS.md`、`SP`、`User Query` 和全部冲突用例进入 `formal`。上游 Linux OCI 镜像由 Crane 无守护进程导出，工作区和 Skill 映射到项目后经 LocalRAG 执行，再使用官方 checklist prompt 评分。
- **BFCL V4**：固定随机种子，从 `multi_turn_base`、`multi_turn_miss_param`、`irrelevance`（hallucination）和 `format_sensitivity` 各抽 50 条。复用官方生成流程和 scorer；前三类使用原生 FC，格式敏感性按官方定义使用 prompting mode。

所有上游 commit、选择规则和运行参数都进入结果 manifest。`formal` 是完整正式配置，`smoke` 只用于检查链路。

## D 盘目录

所有评测专用内容都在 `D:\my-rag\benchmarks`：

- `.sources`：固定 commit 的上游源码
- `.tools`：Crane
- `.bfcl-runtime`：BFCL 独立 Python 环境
- `.cache`：pip、Hugging Face 和临时文件
- `results`：任务工作区、OCI 镜像缓存、原始证据和报告

这些目录不会提交到 Git。评测会读取产品已有模型密钥，但不会复制密钥到结果。

## 已完成的一次性准备

```powershell
.\benchmarks\run.ps1 -Action setup
```

查看可用模型配置：

```powershell
.\benchmarks\run.ps1 -Action profiles
```

在不调用模型的情况下核对任务规模：

```powershell
.\benchmarks\run.ps1 -Action plan -Suite formal
```

## 正式运行

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite formal `
  -ProfileId "<被测模型配置 ID>" `
  -JudgeProfileId "<OctoBench 评审模型配置 ID>"
```

命令开始时会打印 `RUN_ID`。中断后使用同一个 ID 继续；已完成 case 不会重跑，BFCL 官方结果文件也会继续写入：

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite formal `
  -ProfileId "<被测模型配置 ID>" `
  -JudgeProfileId "<评审模型配置 ID>" `
  -RunId "<先前打印的 RUN_ID>"
```

最终产物是 `results/<RUN_ID>/summary.md` 和 `summary.json`。

## 分数边界

- Harness-Bench 报告官方程序化 `outcome_score`，不伪造上游代理日志的 process score。
- OctoBench 使用官方用例与 checklist，但环境适配为 Windows/PowerShell，只适合本项目版本间纵向比较。
- BFCL 是固定子集，不等同于完整榜单分数；`selection.json` 保存了所有正式 case ID。
