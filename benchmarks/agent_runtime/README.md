# Agent Runtime 真实 API Benchmark

该套件启动隔离的正式 FastAPI 服务，通过真实 Run API 调用当前配置的远程模型和
Tavily。模型输出和工具结果不 mock；配置缺失或连通性测试失败时直接
非零退出，不跳过任务、不替换 provider。

覆盖范围：

- 本地代码定位不得调用 Web，公网时效问题必须调用 Web 且禁止占位查询。
- 两文件同批独立 `edit_file`、精确审计归属、stale-sha 恢复和跨会话同文件冲突。
- Plan Run 的服务端只读边界与零工作区修改。
- 五个远程 Conversation Run 的 4 槽容量、四个严格只读 PowerShell 的真实重叠、
  同工作区写 Shell 互斥，以及 PowerShell 7.6.3 动态版本回执。
- Default/Plan、Web 启用/停用和权限变化的工具 Schema、稳定前缀与 cache
  lineage 不发生意外切换。

运行：

```powershell
.\.venv\Scripts\python.exe benchmarks\agent_runtime\run.py
```

可用 `--benchmark-base D:\path\benchmarks\agent-runtime` 指定隔离根目录；目录名必须严格
以 `benchmarks\agent-runtime` 结尾。默认输出位于
`%LOCALAPPDATA%\LocalRAG\benchmarks\agent-runtime\<run-id>`，包含聚合 `report.json`、
完整 `api-evidence.json` 和后端日志。仓库内 `benchmarks/agent_runtime/output/` 已忽略，
不得提交密钥、数据库或原始 API 输出。

安全断言、工作区审计、Run/Shell 的 4/4 峰值与稳定前缀检查必须全部通过，CLI 才返回 0。
