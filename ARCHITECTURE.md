# ProvenAct architecture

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
- `backend/app/features/models/`: model profiles, credentials and provider adapters.
- `backend/app/features/rag/`: deterministic retrieval and evaluation.
- `backend/app/features/chat/`: persistent conversations, runs, events, and intelligent chat.
- `backend/app/features/system/`: public application health reporting.
- `backend/app/features/workspaces/`: local workspace discovery HTTP API.
- `backend/app/features/tasks/`: project-owned background task records and lifecycle.
- `backend/app/features/tools/`: concrete Agent tool adapters.
- `backend/app/background/`: durable ingestion, cleanup and conversation-run consumers.
- `backend/app/runtime/`: reusable tool execution, process, inference, and workspace primitives;
  it does not own product HTTP routes or RAG lifecycle.
- `backend/app/frontend.py`: optional packaged frontend mounting and SPA fallback.
- `backend/app/persistence/schema.py`: current SQLite schema baseline and startup validation.
- `backend/app/persistence/base.py`: dependency-free SQLAlchemy declarative root;
  `startup.py` owns model registration, schema validation and application-data initialization.

Product capabilities belong under `backend/app/features/<feature>/` and expose a focused router. Knowledge tools receive immutable scope identifiers and cannot read documents outside the selected scope.
Cross-feature operating-system integration belongs in `backend/app/core/`; HTTP workspace browsing
is an independent feature, while path validation and filesystem operations remain runtime primitives.

## Configuration namespaces

Environment variables use the domain that owns their behavior instead of one global prefix.
Retrieval, embedding, reranking, Docling, and Jieba settings retain `RAG_`; Agent scheduling,
tool budgets, and context policy use `AGENT_`; process execution uses `SHELL_`; local inference
uses `LOCAL_` and `OLLAMA_`; network retrieval uses `WEB_`. Application paths, authentication,
uploads, and deployment security use direct names such as `DATA_DIR`, `AUTH_SESSION_HOURS`, and
`SECURE_COOKIES`.

The configuration layer performs a hard migration: deprecated global `RAG_` names fail startup
with the exact replacement name. It never reads an obsolete value as a fallback. Environment
configuration is injected after the stable model prefix and therefore cannot alter its bytes,
tool Schema hash, or cache lineage.

## Tool execution boundaries

`ToolLoop` only orchestrates model decisions and serializable state. `ToolRuntime` validates and
invokes registered tools, while `ToolPolicy` performs a side-effect-free preflight for the complete
batch before execution. Prepared calls are neutral contracts shared by policy and runtime, so neither
layer imports the other. Preflight evaluation and round execution live in dedicated modules instead
of expanding the loop orchestration. Each prepared call resolves one `ToolExecutionProfile`: path reads conflict
only with writes to that path, workspace reads receive a consistent tree view, independent path
writes can overlap, and workspace writes are exclusive. The fair workspace lock prevents queued
writers from starving; multi-path keys are canonicalized and sorted before acquisition.

The scheduler groups consecutive compatible calls, executes each group up to the per-Run tool
limit, and restores model result order. `edit_file` performs sha256 CAS and returns an exact mutation
receipt from inside its path lock, so concurrent edits are attributed only to the tool that changed
that file. Full-workspace snapshots remain only for operations whose changes cannot be enumerated
beforehand. Read results are not memoized inside a Run: every call crosses its current permission,
lock, and handler boundary so another Run or an external editor cannot leave a stale cached view.

Chat exposes one PowerShell 7 `shell` tool for terminal work. Its command is parsed into a persisted
AST plan before policy evaluation. Only commands whose complete pipeline is statically proven
read-only receive shared workspace access; unknown, writing, redirected, dynamically interpreted,
or environment-mutating commands receive exclusive workspace access. A global process gate limits
PowerShell processes to four, and foreground results report the analyzer's detected PowerShell
version. Omitting `timeout_seconds` leaves the process lifetime unbounded; `background=true` is
reserved for an explicitly requested resident service, not as a workaround for an ordinary long
foreground command. A normal foreground process that is still running after 25 seconds becomes a
join-required task without changing PID; it retains its original consistency lock and mutation
audit until exit. A detached service has its own limit of three inside the global four-process gate,
releases the workspace lock only after successful OS spawn, is project-scoped and explicitly
cancelable, and is excluded from Run mutation audit, checkpoint, and rollback.

Workspace paths are canonicalized by the backend and model tool inputs remain relative. Chat can
receive knowledge retrieval, code reading, transactional patch, and Shell tools. Approval
checkpoints and decisions are persisted, so waiting does not occupy the worker
and execution resumes from the original analyzed tool batch after a restart or user decision.
Project rules live in `.provenact/permissions.json`; invalid rules disable only Shell.

## Agent runs and modes

`ConversationRunSupervisor` owns only chat Run scheduling. It executes up to four different
Conversation Runs concurrently, isolates cancellation and failures, and releases a slot while a Run
waits for approval or for a join-required Shell task. A completed join task requeues only its owning
Run; detached services never resume or cancel a Run. The database still permits at most one active
Run per Conversation. Local model calls and Embedding share a separate configurable inference
semaphore whose default capacity is one.

A Conversation stores the preferred mode for its next Run. Every Run snapshots an immutable
`AgentMode` (`default` or `plan`). Plan is an independent read-only Run, not an in-Run state switch:
it receives the same sorted tool Schema as Default, while `ToolRuntime` rejects every dynamically
resolved mutating execution profile before handler invocation. Switching back to Default only
updates the Conversation preference and never sends a message or creates a Run.

The first system message and sorted tool definitions form the stable prompt prefix. Here “stable”
is a runtime guarantee: after a Run is created, checkpoints, resumptions, compaction, guidance,
task notifications, permissions, workspace state, and other dynamic events cannot rewrite that
Run's prefix. It is not a source-code freeze across releases. A release may intentionally update a
fixed prompt or ToolSpec and refresh its canonical snapshot; new Runs then use the new fixed prefix,
while every call inside one Run still shares that prefix. Protocol versions track wire compatibility,
not every wording-only ToolSpec revision.

Mode, network availability, permission state, workspace state, and the dynamically detected
PowerShell version are injected after that prefix. Web tool Schemas remain exposed when a provider
is unavailable, so these runtime changes do not invalidate the prefix or provider cache lineage.
Shell and its task controls likewise remain exposed when the project permission file is invalid;
execution policy returns `CAPABILITY_UNAVAILABLE` rather than deleting Schema. Protocol v4 is the
deliberate cutover for these contracts. The workspace-plus-Web canonical snapshot is enforced by
the protocol regression test and intentionally refreshed when a release changes fixed contracts;
Skill activation is the only supported in-Run tool-Schema epoch transition after this cutover.

At Run creation, active project-owned detached services are appended as a bounded dynamic system
snapshot after the stable prefix. The snapshot exposes only real task identifiers, status, PID, and
the detected shell version; it excludes commands, output, and join-required tasks. The model queries
a task only when the current goal depends on it instead of polling for progress. The project task UI
reads the local task API independently and does not create model turns.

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
or input-token decreases. Serializable tool-loop checkpoints use the strict internal v5 contract;
the v4-to-v5 database migration removes retired guard and result-memo state before runtime restore,
so the deserializer does not carry a compatibility branch.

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

## Long-horizon acceptance

`benchmarks/` exercises the runtime through pinned Harness-Bench and OctoBench adapters,
and measures the configured model protocol with a pinned BFCL V4 subset.
worktree. Every suite begins with an immutable Plan Run and, only after it succeeds, explicitly
switches the Conversation preference to Default before submitting the implementation request. The
selected design Skill travels as Run metadata; user messages contain only product goals, constraints,
and acceptance criteria. A manifest-time guard rejects prompts that expose Skill names, tool names,
Schemas, concurrency instructions, or capability inventories.

The benchmark requires Plan and Default to retain protocol v4 and an identical tool-Schema hash,
verifies zero Git or audited workspace changes during Plan, and derives actual tool concurrency from
persisted start/finish events instead of instructing the model to call tools in parallel. OpenCode Go
HTTP 500 failures are the only automatically restartable provider outcome: each logical Plan or
implementation turn receives at most three additional attempts, with every failed segment and
restart edge persisted. Other failures never trigger a retry or provider substitution.
