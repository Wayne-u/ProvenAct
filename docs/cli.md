# ProvenAct CLI

CLI 与网页端共享同一个 FastAPI 后端、项目、对话、模型配置和运行记录。CLI 只在 `cli/` 内实现终端交互；后端通过 `/api/health` 的协议版本字段明确校验兼容性。

## 安装

需要 Windows 10/11、Python 3.12+ 和 Node.js 22.12+。完整首次安装会同时安装 CLI：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1
```

只重新安装或更新 CLI：

```powershell
.\scripts\install-cli.ps1
```

安装脚本构建 `cli/` 并通过 npm link 注册 `provenact`。它保留到当前仓库的链接，因此 CLI 能使用仓库内的 Python 环境、后端与凭据桥接脚本。

## 首次使用

```powershell
provenact doctor
provenact auth login
provenact
```

若 8000 端口已有兼容的 ProvenAct 后端，CLI 会直接共享；否则会静默启动仓库内的 FastAPI。`provenact server stop` 只停止由 CLI 自己启动且通过健康检查确认的进程。

会话 Cookie 存入 Windows Credential Manager，CLI 配置存入 `%APPDATA%\provenact\config.json`，后端日志位于仓库 `logs/`。API Key 仍由后端的系统凭据库管理，不写入 CLI 配置。

## 交互模式

CLI 只匹配启动时的精确工作目录，并停留在项目主页，不会自动进入父目录项目、上次项目或第一条对话。目录尚未注册时仍可浏览本地文件；第一次发送消息或使用 `/new` 会自动创建项目与对话。

- `Ctrl+P`：切换项目、对话或模型
- `Shift+Tab`：在蓝色 Build 模式与橙色 Plan 模式之间切换
- `Ctrl+O`：依次展开工具参数、Shell 详细输出，再折叠全部工具详情
- `Ctrl+B`：打开当前会话的后台任务面板；`Enter` 查看详情、`S` 二次确认停止、`L` 加载更早输出
- `↑` / `↓`：输入区没有打开菜单时浏览当前模式的历史输入，并可回到浏览前的草稿
- `PgUp` / `PgDn`：滚动 CLI 自己维护的会话视口；主会话、管理、选择、后台任务和补全菜单都支持鼠标滚轮
- `Ctrl+E`：在 `$VISUAL`、`$EDITOR` 或记事本中编辑多行提示
- `Ctrl+C`：运行中取消；有草稿时清空；空闲时退出
- `!`：进入粉色标识的 PowerShell 输入态，进入后触发符自动隐藏；也可用 `!<command>` 直接执行，输入为空时按 `Backspace`、`Delete` 或 `Esc` 返回对话
- `/`：打开完整命令预览；输入字符筛选，`↑`/`↓` 选择，`Enter` 执行，`Tab` 补全，`Esc` 收起
- `@`：统一搜索并添加项目文件、项目目录和已挂载知识库
- 将一个或多个文件拖入 Windows Terminal：自动作为下一条消息的附件加载
- `/<skill-name>`：选择可手动调用的 Skill，继续输入任务后发送
- `/new [名称]`、`/session`、`/home`：新建对话、管理会话或返回项目主页；已归档会话按 `Enter` 恢复后留在管理页并移回未归档分组
- `/clear`、`/rename <名称>`：经确认清空当前会话，或直接重命名
- `/model`：打开模型二级菜单，并标记支持视觉输入的模型
- `/thinking [off|low|medium|high|xhigh|max]`：打开 Thinking 二级菜单，或直接设置强度
- `/permission [ask|auto|full_access]`：打开权限二级菜单，或直接设置权限
- `/mode [default|plan]`：打开 Build/Plan 二级菜单，或直接设置运行模式
- `/context`、`/compact`：在聊天页内展开/收起可视化上下文预算，或执行上下文压缩
- `/queue`：管理当前对话的排队消息；`↑`/`↓` 循环选择，`E` 撤回编辑，`G` 转为当前运行的引导，`Ctrl+D` 删除
- `/fork [run-id]`：从当前最新或指定终态运行创建分叉对话；兼容 `/folk`
- `/revert [run-id]`：选择历史检查点，再选择仅会话、仅代码或同时回退
- `/ref <目录|kb:id|folder:kb:folder>`：高级引用语法，保留用于脚本化输入
- `/clear-scope`：清空输入框内待发送的 Skill、附件和引用
- `/details`：依次展开全部工具参数、Shell 详细输出，再折叠
- `/attach <run-id>`：续接当前对话中的已有运行
- `/project`、`/model`：管理项目或切换模型；已归档项目按 `Enter` 恢复后留在管理页并移回未归档分组
- `/skills`：直接输入关键词搜索，用 `Space` 勾选开关、`Enter` 批量保存；可移除 Skill 用 `Ctrl+D` 二次确认卸载
- `/knowledge`（`/kb`）：每项用 `Space` 勾选挂载、`Enter` 批量保存，知识库不在 CLI 项目管理页删除
- `/cancel`、`/help`、`/exit`：运行控制、完整帮助与退出

工具调用默认显示单行紧凑摘要。第一次按 `Ctrl+O` 展开全部工具的参数与结果，User Shell 也使用同样的左侧轨道样式；第二次追加 User Shell 的原始输出，第三次折叠全部。Shell 命令前使用粉色 `!` 标识，原始输出按 PowerShell 的普通等宽文本样式显示。其他工具展开后的每个参数和结果仍保持单行，避免长记录淹没对话。命令需要审批时，终端会展示原因、命令、工作目录、目标和风险，可用方向键选择并按 `Enter` 确认，也保留数字快捷键。关闭 CLI 不会取消运行；再次进入对应对话会恢复已持久化的消息与工具事件。

模型运行期间输入区、`/` 命令和设置菜单保持可操作。普通消息按 `Enter` 后加入最多三条的 FIFO 队列，并保存当时的模型、Thinking、权限、引用与附件；运行空闲后由服务端依次提升为正常运行。`/queue` 可撤回编辑、删除，或将选中项立即转为当前运行的引导。编辑会暂停自动提升，`Ctrl+X` 取消编辑。等待工具批准时按 `Tab` 在批准卡片和排队输入之间切换；切到输入后批准卡片收成一行，转为引导会使旧批准请求失效。

用户主动执行的 Shell 命令不会自动触发模型回答。命令、退出码和稳定输出投影会追加到后续模型上下文，完整 stdout/stderr 保存在工具 Artifact；这一追加不会改写既有静态前缀。Shell 使用当前项目根目录并继承用户环境，状态栏会明确标记 `Unrestricted`。Git 项目的回滚快照覆盖已跟踪文件和未被 `.gitignore` 排除的未跟踪文件；仅代码回滚不会处理手动 Shell 或外部编辑产生的未审计改动。

输入区和已发送的用户消息统一使用无背景、无侧边轨道的紧凑样式，以模式色上下横线和 `›` 提示符区分 Build、Plan 与 Shell。Skill、项目和会话管理页会按终端高度扩展列表，支持方向键首尾循环、`PgUp`/`PgDn` 翻页和 `Home`/`End` 跳转。Skill、附件和引用以内嵌标签显示在输入区中；输入为空时用 `←`/`→` 选择标签、按 `Backspace` 删除。单行状态栏显示当前模式、模型、Thinking、项目路径、Git 分支、权限模式和上下文占用。终端拖入文件本质上由终端发送绝对路径；CLI 只在确认路径确实指向本地文件后才将其转为附件，普通粘贴文本仍作为提示内容。

## 无头与脚本模式

直接提问：

```powershell
provenact ask "概括这个项目的架构"
Get-Content .\prompt.md | provenact ask --quiet
provenact ask "检查附件" --file .\report.pdf --ref src
```

机器读取使用 NDJSON；每行是 `event` 或最终 `result`：

```powershell
provenact ask "运行测试并说明失败" --json > run.ndjson
provenact attach <run-id> --json
```

无头模式不会自动批准工具。运行进入审批状态时退出码为 6，运行保持等待；可用以下命令显式处理后再接入：

```powershell
provenact run status <run-id>
provenact run approve <run-id> <approval-id> --decision once
provenact attach <run-id>
```

`--decision` 只接受 `once`、`conversation` 或 `reject`。运行控制还包括 `run cancel` 和 `run retry`。

## 管理命令

```text
provenact project       项目列表、创建、重命名、归档、恢复和删除
provenact conversation  对话列表、创建、重命名、归档、清空和删除
provenact model         模型列表、CLI 默认模型、服务端默认模型和连接测试
provenact knowledge     知识库列表、创建、挂载、卸载和删除（别名 kb）
provenact skill         项目 Skill 列表、开关和卸载
provenact config        CLI 本地主题、Thinking、权限、模式和服务地址
provenact auth          登录、状态、改密和退出
provenact server        后端状态、启动、停止和日志路径
```

永久删除和清空必须显式传入 `--yes`。`model test` 会执行真实模型回答和工具调用测试，会产生 API 用量。

## 退出码

| 退出码 | 含义 |
| ---: | --- |
| 0 | 成功 |
| 1 | 参数、输入或本地执行错误 |
| 3 | 登录、权限或 API 协议/响应契约错误 |
| 4 | 无法连接后端 |
| 5 | API 请求或 Agent 运行失败 |
| 6 | 无头运行正在等待工具审批 |

## 终端兼容

推荐 Windows Terminal 或新版 PowerShell 终端。CLI 在独立终端画面中维护固定高度的会话视口，主会话支持鼠标滚轮、拖动右侧紫色轨道和 `PgUp`/`PgDn`，同时保留输入框 `↑`/`↓` 历史；管理、选择、后台任务和 `/`、`@` 补全菜单也支持滚轮。主会话启用标准鼠标上报以支持拖动轨道，选择终端文本时需按住 `Shift` 拖动。模型回答期间输入框和补全菜单保持响应，普通提交进入排队而不会启动并行回答；运行上下文按与 Web 端相同的事件后 75ms 防抖快照即时更新。展开工具详情会保留当前滚动偏移，退出后会恢复进入 CLI 前的终端画面。窄窗口会自动压缩标题栏。设置 `NO_COLOR=1` 可完全关闭显式颜色。交互模式需要 TTY，CI 和管道中请使用 `ask`、`attach` 或管理子命令。
