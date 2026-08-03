# Context and Task Reliability Worklog

## Baseline

- Scope: backend backbone, necessary Web behavior, and Harness benchmarks. CLI is excluded.
- Starting commit: `967f56e` with a clean worktree.
- The first test attempt used the system Python and could not import project dependencies. Re-running through `.venv` established a clean baseline: 43 targeted context and tool-loop tests passed.
- Static prefix invariant: context maintenance may rewrite only the dynamic tail. The first system message and tool schema hash must remain unchanged.

## Step 1 — Compaction and tool-result budgets

### Why

Active context compaction propagated failures out of the state observer, which could fail an otherwise usable Run. Tool-result projection also used the Run's original tool budget after an epoch had expanded the active buffer, allowing successful tools to become empty projections.

### Changes

- Automatic active compaction now returns `skipped`, `compacted`, or `failed`; failures remain diagnostic and no longer terminate an otherwise usable Run. Three consecutive failures suppress further semantic attempts in that Run.
- Old tool results are deterministically projected to persisted execution handles before semantic compaction. The newest raw group remains intact. A provider context-length rejection gets one retry with tool arguments replaced by hashes; no tool group is dropped.
- The first system message and tool schema hash are unchanged across an epoch. The existing prompt prefix hash is preserved instead of being reset.
- Tool-result budgets now use the active buffer after an epoch. Minimal projections are never empty, and `read_tool_output` can page a small result retained in `ToolExecution` when no separate Artifact was needed.

### Plan review

- Corrected the initial idea of dropping old complete tool groups from the compaction request: that could lose semantics. The implemented retry keeps every group and only projects reproducible result/argument payloads.
- Corrected a first implementation that allowed micro-compaction to cancel an already-triggered semantic epoch. Pressure is now latched for the current attempt while the recorded `before_tokens` remains the true pre-projection waterline.
- Full regression caught a static-prefix violation caused only by revising the `read_tool_output` tool description. The description was restored byte-for-byte; the internal capability extension does not alter the schema.

### Verification

- Ruff passed for all touched Python modules.
- 60 focused context, projection, artifact, and tool-loop tests passed.
- Full backend run initially reached 543 passes with one canonical Prefix Hash snapshot failure; the offending schema text was restored. The final full run passed all 544 tests with one existing Starlette deprecation warning.

## Step 2 — Durable task completion delivery

### Why

Terminal Shell tasks were remembered only inside one in-memory tool-loop state and only when owned by the current Run. A task that finished after its source Run changed state could therefore leave a later Run polling forever or never receive the result. Non-zero Shell exits were also persisted as successful tasks unless they timed out.

### Changes

- Runtime tasks now retain a durable notification claim: the Run that consumed the result and the consumption timestamp.
- Existing Run boundaries query unconsumed terminal tasks by conversation, not by source Run. They append a structured `<runtime_task_event>` user message containing command, directory, status, exit code, duration, output tails, artifact path, and error.
- Delivery is acknowledged only after the existing boundary observer persists the updated tool-loop state. A Run that ends before acknowledgement leaves the task available for the next Run. Atomic per-task claims prevent duplicate delivery events.
- Existing terminal rows are marked consumed during migration so an upgrade does not replay stale task history. Tasks active during migration remain eligible when they later terminate.
- Detached and join Shell tasks now treat every non-zero process exit as failed, and `task_status` reports every terminal non-success as an error.

### Plan review

- Kept notification delivery inside the existing Run-boundary callback instead of introducing an event bus or new Run type. This preserves the current persistence-before-ack ordering and limits the change to the task/session backbone.
- The task event is appended only to the dynamic tail. No system prompt or ToolSpec description changed, and the canonical tool-protocol prefix snapshot remains the guardrail.
- The consumption claim is conversation-scoped and revalidated against a still-running target Run. This closes both cross-session leakage and terminal-state races without adding retry fallbacks.

### Verification

- Ruff passed for all touched task, Run-boundary, migration, and test modules.
- 36 focused tests passed, covering cross-Run delivery, command/output payloads, persistence, terminal races, restart migration, non-zero exits, guidance coexistence, and the canonical static Prefix Hash snapshot.
- The complete backend regression passed all 549 tests with one existing Starlette deprecation warning.

## Step 3 — Continue safe work during yielded Shell tasks

### Why

A mutating Shell command that exceeded the foreground window kept a workspace-wide lock until process exit. The tool guard also rejected every subsequent workspace operation. This made harmless reads and a version-checked README edit wait behind a long compiler or training process even when the files did not overlap.

### Changes

- A yielded mutating `shell_join` now holds the workspace lock only while its before/after audit snapshots are captured, not for the full process lifetime.
- Writer Shell startup remains serialized through the foreground window. The gate is released only after the command finishes or its durable `shell_join` row exists, closing the pre-registration race between two Runs.
- While that writer is active, path reads, repository reads, and `edit_file` path writes may continue. A second workspace-writing Shell still fails immediately with `WORKSPACE_BUSY` and the blocking task ID.
- Conflict lookup is workspace-scoped rather than Run-scoped, so another conversation using the same project cannot bypass the Shell writer check.
- Read-only yielded Shell tasks retain their shared workspace lock and continue to block writes, preserving the consistency of long read operations.
- Explicit `background=true` services retain their existing non-blocking behavior; this step does not turn a long-running development server into a permanent command barrier.
- Existing `edit_file` resource hashes and atomic patch staging remain the conflict detector. A stale model read is rejected as `RESOURCE_CHANGED` during patch preparation.

### Plan review

- The initial implementation also guarded explicit detached services. Review rejected that expansion because it would let a development server block later builds indefinitely and was not required to fix yielded task parking.
- Full regression exposed a startup race after removing the broad lock: two short writer Shell calls could begin before either had a task row. A narrow startup gate now preserves serialization without reintroducing the long process lock.
- Background mutation auditing remains intact: the recorder captures a stable snapshot under the lock immediately before process execution and another after exit. Only the process interval is unlocked.
- No prompt, tool description, context serializer, or CLI code changed, so this step cannot alter the static prefix.

### Verification

- 29 focused runtime-task, lock, mutation-recorder, Shell serialization, and canonical prefix tests passed.
- New coverage verifies that reads and a README path-write lock can proceed during a yielded writer Shell, while a second writer Shell is rejected immediately.
- The complete backend regression passed all 550 tests with one existing Starlette deprecation warning.
