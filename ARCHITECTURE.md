# Local RAG architecture

Retrieval is scoped in SQLite first, then executed against the LanceDB child table:

```text
folder/tag filters -> active document ids -> query plan -> Vector + FTS -> RRF
                   -> rerank -> source coverage -> parent expansion
                   -> task budget -> grounded answer and citations
```

Every knowledge base owns a `children` table for Vector/FTS candidates and a `parents` table for contextual expansion. A document has one primary folder, optional tags and immutable versions. Only the active version participates in retrieval. Deleted documents are excluded immediately and cleaned by durable storage operations.

## Backend

- `backend/app/main.py`: application assembly and global security middleware.
- `backend/app/core/`: application settings and shared API contracts.
- `backend/app/persistence/`: SQLAlchemy metadata, relational sessions and LanceDB storage.
- `backend/app/ingestion/`: document parsing, chunking and ingestion pipeline.
- `backend/app/features/auth/`: administrator authentication and persistent login throttling.
- `backend/app/features/files/`: folders, tags, versions, directory imports and trash.
- `backend/app/features/rag/`: deterministic retrieval and evaluation.
- `backend/app/features/chat/`: persistent conversations, runs, events, and intelligent chat.
- `backend/app/features/tools/` and `backend/app/runtime/`: scoped knowledge tools, context budgets,
  shared tool execution, inference coordination and background work.
- `backend/app/migrations/file_management.py`: offline, idempotent file-management migration.

Product capabilities belong under `backend/app/features/<feature>/` and expose a focused router. Knowledge tools receive immutable scope identifiers and cannot read documents outside the selected scope.

## Tool execution boundaries

`ToolLoop` only orchestrates model decisions and serializable state. `ToolRuntime` validates and
invokes registered tools, while `ToolPolicy` performs a side-effect-free preflight for the complete
batch before execution. Chat exposes one PowerShell 7 `shell` tool for terminal work. Its command
is parsed into a persisted AST plan before policy evaluation, then executed by the shared
`CommandExecutor` only after the complete permission bundle is allowed.

Workspace paths are canonicalized by the backend and model tool inputs remain relative. Chat can
receive knowledge retrieval, code reading, transactional patch, and Shell tools. Approval
checkpoints and decisions are persisted, so waiting does not occupy the worker
and execution resumes from the original analyzed tool batch after a restart or user decision.
Project rules live in `.my-rag/permissions.json`; invalid rules disable only Shell.

The exact project-root `AGENTS.md` is loaded as a bounded UTF-8 regular file and snapshotted into
the Run scope. Its fixed system message participates in preview and execution token budgets and is
preserved across checkpoints, retries, forks, and L3 generations without rereading the workspace.
Public Run payloads expose only its path, digest, and byte count. Project instructions can guide
code, architecture, tests, and workflow, but cannot expand tool, workspace, network, approval, or
credential authority.

## Context generations

Tool results receive one immutable model projection on first exposure; oversized source bytes are
stored in a checksummed Artifact. Within one Context Epoch, messages are append-only and the full
tool Schema remains fixed. The prompt-lineage guard rejects message-prefix rewrites, Schema changes,
or input-token decreases.

Generation compaction is the only operation that lowers model-visible input. It triggers with 20K
tokens remaining in the active profile's input budget and commits only at or below the lower of 30%
or 48K tokens. Recent complete tool groups that do not fit this hard cap are folded into the same L3
summary. A Run remains the same durable operation while its Generation pointer and Context Epoch
advance. L3 current state, rollups, and bounded facts own long-term goals, constraints, decisions,
progress, verification, and exact values. All three remain model-visible and participate in the
post-compaction hard-cap calculation; there is no separate periodic Session Memory, Run Handoff,
or historical receipt compaction.

## Frontend

- `frontend/src/app/`: application shell and route assembly.
- `frontend/src/features/`: feature-owned UI and state.
- `frontend/src/shared/`: API transport and shared contracts.
- `frontend/src/test/`: UI tests.

File-management state should remain in its feature module rather than expanding the application shell.
