# Tool Runtime 真实 API Benchmark

该 benchmark 在仓库外创建隔离运行目录，复制当前数据库配置，启动正式 FastAPI 服务，
并使用已配置的 `opencode_go/deepseek-v4-flash`（high thinking）执行两个真实任务：

- `normal`：同批并发读取、运行时文件版本、`edit_file`、后台 Shell、`task_status`、
  PowerShell 实测版本和完整测试结果。
- `conflict`：在模型读取后由外部进程修改文件，验证 `RESOURCE_CHANGED`、重新读取、
  保留外部字段并完成目标。

运行：

```powershell
python benchmarks/tool_runtime/run.py
```

可用 `--benchmark-base D:\path\benchmarks\tool-runtime` 指定根目录，该路径必须以
`benchmarks\tool-runtime` 结尾。命令输出最终 `report.json` 的绝对路径。运行目录保留
API 证据与服务日志；仓库只提交脱敏验收摘要，不提交密钥、数据库或临时工作区。
