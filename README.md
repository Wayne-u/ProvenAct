# Local RAG

单用户、本地优先的高级 RAG 知识库。文档、索引、聊天记录和评测结果均保存在本机；Ollama 负责本地模型推理，项目本身不依赖 Docker。

## 功能

- 多知识库和持久导入任务，支持文件、目录快照与单网页导入
- 一键将本机 Zotero 文献库及 PDF 附件导入知识库，并增量更新变化的文献
- PDF、DOCX、PPTX、XLSX、CSV、Markdown、HTML、图片及常见源码
- Docling OCR、版面和表格解析，Markdown/代码结构化切分
- LanceDB 向量检索 + Jieba/BM25 + RRF + Qwen3 Reranker
- 严格依据证据回答、SSE 流式接口、页码和原文引用
- 检索阶段调试、Recall/MRR/nDCG 与模型裁判评测
- Ollama 和任意 OpenAI 兼容模型配置，API Key 存入系统凭据库

## 环境要求

- Windows 10/11
- Python 3.12+
- Node.js 20+
- [Ollama](https://ollama.com/download)

当前机器首次安装需要下载 Docling、PyTorch 和本地模型，耗时取决于网络速度。

## 快速开始

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1
.\scripts\dev.ps1
```

浏览器打开 `http://localhost:5173`。生产模式运行：

```powershell
.\scripts\start.ps1
```

生产模式由 FastAPI 同时提供 API 和已构建前端，访问 `http://127.0.0.1:8000`。

在知识库的“资料”页点击“一键导入 / 更新”即可同步 Zotero。同步时需要保持
Zotero 桌面程序运行，并在 Zotero 设置中启用本地 API。

如果已经有兼容模型服务，可跳过 Ollama 模型下载并在设置页添加配置：

```powershell
.\scripts\setup.ps1 -SkipModels
```

## 默认模型

- 对话：`qwen3.5:4b`
- Embedding：`qwen3-embedding:0.6b`，1024 维
- Reranker：`Qwen/Qwen3-Reranker-0.6B`，首次检索时从 Hugging Face 下载

8GB 显存机器默认让 Reranker 在 CPU 运行，避免与 Ollama 争抢显存。可在 `.env` 中将 `RAG_RERANKER_DEVICE` 改为 `cuda`。

## 数据目录

运行数据在 `data/`：

- `metadata.db`：知识库、任务、对话、模型配置和评测元数据
- `lance/`：向量与全文索引
- `uploads/`：原始资料
- `artifacts/`：Docling 结构化解析结果

该目录已加入 `.gitignore`。删除知识库或文档时，对应索引和文件会一并清理。

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests
cd frontend
npm test
npm run build
```

API 文档位于 `http://127.0.0.1:8000/docs`。关键接口包括 `/api/knowledge-bases`、`/api/retrieval/debug`、`/api/conversations/{id}/messages/stream`、`/api/evaluations` 和 `/api/model-profiles`。

## 当前边界

首版不包含登录、多租户、Agent、云盘连接器、音视频处理、目录实时监听或整站爬取。Embedding 模型维度与知识库索引绑定；需要更换时应新建知识库并重新导入资料。
