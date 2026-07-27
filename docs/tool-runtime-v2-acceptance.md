# Tool Runtime V2 验收摘要

验收对象为 `codex/light-context-management` 分支上的 Tool Runtime V2。报告不包含 API Key、
认证令牌、数据库或临时工作区内容；原始运行证据保留在本机隔离 benchmark 目录。

## 真实 API 任务

运行命令：

```powershell
.venv\Scripts\python.exe benchmarks/tool_runtime/run.py
```

最终通过的 Run ID 为 `tool-runtime-20260727T183824Z-a1bd7f2a`，模型为
`opencode_go/deepseek-v4-flash`，thinking effort 为 `high`。

| 场景 | 验收结果 |
|---|---|
| 正常修复 | 两个独立 `read_file` 同批并发；`edit_file` 成功；后台单测和 `task_status` 成功 |
| 调用质量 | 零工具失败，未调用 Web，没有占位探针 |
| PowerShell | 后台任务记录与独立探测均为 `7.6.3` |
| 外部冲突 | 恰好一个 `RESOURCE_CHANGED`，随后一次重读即恢复 |
| 数据保留 | 最终 `mode=stable`，外部写入的 `revision=2` 保留 |

报告位置：

```text
%LOCALAPPDATA%\LocalRAG\benchmarks\tool-runtime\
  tool-runtime-20260727T183824Z-a1bd7f2a\report.json
```

报告 SHA-256：

```text
9E53B528C2A257C1E6B3B3ED636BA66A4F823EF61C72A186A2BC134100D0FBD3
```

## 浏览器验收

使用 Playwright CLI 的 headed Chrome 会话打开真实 benchmark 数据：

- 正常任务页展示后台任务完成态、PowerShell `7.6.3` 和完整输出入口。
- 冲突页展示 `find_files` 的 `config.txt` 模式、失败的 `edit_file` 详情、
  `RESOURCE_CHANGED` code，以及保留 `revision=2` 的最终结果。
- 两个页面均为 0 console error、0 console warning；检查到的 API 请求均为 HTTP 200。

本机证据：

| 文件 | SHA-256 |
|---|---|
| `output/playwright/tool-runtime-final/normal-runtime.png` | `B4A042B0B17A1116F8AA4AD9C882128B634F27AD30DD70828ADD310007C1DF5C` |
| `output/playwright/tool-runtime-final/conflict-recovery.png` | `30C3BBA40AF3DF4FDDE3BF4CC27A7E1BA83E123E5EC60B47B0F11434C7E686CE` |
| `output/playwright/tool-runtime-final/trace/trace-1785176630363.trace` | `BB786A956034180696AD46604AA347CE98E12CFB7BF17B84E26C1E2FEA2F0255` |
| `output/playwright/tool-runtime-final/trace/trace-1785176630363.network` | `09EE9C3583E2F7BA7CC0D9F8884C400320BFCFED6369E6FDE3F8A0CD1E204963` |

仓库现有 Playwright E2E 使用匹配版本 Chromium 复跑，结果为 8/8 通过。

## 自动化质量门禁

- 后端与 benchmark：467 passed。
- 前端单测：23 个测试文件、99 tests。
- 前端生产构建：通过。
- ESLint、Knip、Ruff、`git diff --check`：通过。
- 非阻塞既有提示：Starlette/httpx 弃用警告；Vite 大 chunk 提示。

详细设计动机、逐步提交、删除项和真实问题修复记录见
`docs/tool-runtime-v2-worklog.md`。
