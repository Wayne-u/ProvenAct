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

## Step 4 — Observable delivery and realistic Harness acceptance

### Why

The Web task panel showed process state but not whether a terminal result had reached the model, and durations used fractional seconds. The first Harness draft also let an agent bypass its intended long task by changing a marker file, while the benchmark selection hash did not change when local task content changed.

### Changes

- Runtime task responses now expose the existing notification Run and consumption timestamp. The Web task list and detail modal distinguish `等待通知模型` from `已通知模型`, and durations are rounded to whole seconds.
- The ProvenAct Harness task now starts an unconditional 35-second integration test. Its hook reacts only to the integration/full-suite Shell, then verifies durable task delivery, the emitted Run event, useful file work while Shell was active, no polling loop, and a stable static Prefix Hash.
- Runtime protocol scoring is separated into queue, steering, edit pause, attachments, configuration snapshots, FIFO, task delivery, non-blocking work, and static-prefix checks. Hidden business tests and release-quality checks remain independent so the task cannot pass on model self-reporting.
- Benchmark selection hashes now include the content of each selected task directory, excluding bytecode caches. Editing a prompt, fixture, hook, or oracle therefore invalidates an old preflight instead of silently reusing it.
- A real LLM run (`20260803-131541-custom`) exercised a long Shell, one guided update, two FIFO runs, mixed attachments/references, editing pause, three configuration snapshots, durable completion delivery, and work during the active Shell. All ten runtime protocol checks passed. The total score was `0.831667`; the only failures were hidden partner-mapping behavior and release-report completeness, which correctly remain model/task-quality failures rather than being leaked into the prompt.

### Tool failure review

- The real run contained four `edit_file` `INVALID_ARGUMENT` results. The model had precisely removed all visible text from a test file without selecting its final newline, leaving a one-character `"\n"` file. It then treated that file as empty, while `edit_file` accepted an empty `old_text` only for zero-byte files, and eventually used Shell to write the content.
- `edit_file` now treats a previously read, version-matched whitespace-only file as blank. Ordinary non-empty files still require one exact `old_text` match; unread and stale resources remain rejected. This removes the retry trap without adding full-file overwrite behavior or changing the ToolSpec.

### Plan review

- The first real run exposed the marker bypass, so it was retained only as diagnostic evidence and the fixture/hook were corrected before the scored run.
- The final score was not inflated by adding task-specific instructions after observing business failures. The benchmark's purpose is to test Harness decisions and realistic agent behavior, so hidden business and review misses remain visible.
- No CLI file, system prompt, ToolSpec description, or tool schema changed. The canonical Prefix Hash test passed after the `edit_file` behavior fix.

### Verification

- Real Harness run: `20260803-131541-custom`, 27 tool calls, three successful FIFO Runs, all ten runtime protocol checks passed, score `0.831667`.
- Backend: 552 tests passed; the focused `edit_file` suite passed 20 tests, including zero-byte, newline-only, and whitespace-only files.
- Frontend: 30 files / 129 tests passed; ESLint and the production build passed.
- Benchmark tests: 24 passed. Ruff passed across `backend` and `benchmarks`.

## Step 5 — Quiet milestones and live progress

### Why

The prior CUDA session ran for about 73 minutes and produced 91 persisted assistant notes across 204 model calls and 230 tool calls. Routine reads, retries, and individual tool completions therefore competed with useful results in the conversation, while the Web UI had no stable place for concise live progress.

### Changes

- A short runtime progress policy is appended through `ToolLoopState.head_inputs`. It asks the model to keep routine tool turns silent and report only verified milestones, transitions, blockers, and final results.
- Intermediate assistant notes are persisted only after ten successful tools since the previous note, or immediately after a runtime task result is delivered. Failed retries do not advance the milestone counter.
- Streaming text is projected into one compact progress slot while a Run is active. A completed answer moves into the normal assistant message instead of leaving duplicate partial text behind.
- An expanded active Run shows the three most recent tool records directly below the progress line. Older records remain in the existing timeline, and terminal Runs return all records to that timeline.
- Running tools update elapsed time once per second; completed tools use whole seconds and sub-second work uses `<1 秒`.
- Browser QA exposed two presentation leftovers: the production CSP blocked bundled data-fonts, and the sidebar still displayed the old `Local Agent` name. The CSP now permits only same-origin/data fonts, and the visible brand is `ProvenAct`.

### Plan review

- No event bus, new Run type, polling path, or additional persisted progress model was added. The implementation reuses the existing stream and Run events.
- The progress policy is dynamic tail input. The first system message, ToolSpec definitions, and static Prefix Hash inputs are unchanged.
- Explicit states such as approval, task waiting, compaction, failure, and cancellation override stale streamed prose in the summary.
- A long pre-existing Skill E2E scenario still has an internal hard 120-second timeout whose `finally` cleanup masks the original action. Increasing the command-line timeout cannot override that test-local value, so it was recorded rather than hidden by a product fallback. The responsive real-stack E2E and the focused Run/backend suites pass.

### Verification

- Backend and Harness full regression: 576 tests passed; the static-prefix, task-delivery, compaction, follow-up, and chat suites are included.
- Frontend: 30 files / 130 tests passed; ESLint and the production build passed.
- Real-stack responsive browser E2E passed at desktop, tablet, and mobile widths with no horizontal overflow. Final screenshots were reviewed from `output/playwright/progress-ui-final`.
- Ruff and `git diff --check` passed. CLI files were not changed.

## Step 6 — Durable guidance, stable milestones, and real glass layers

### Why

The latest CUDA Run did consume its guidance and the next model request acknowledged it, but the Web UI
discarded both: `guidance_applied` was filtered from the visible timeline and short continued streams were
briefly rendered as progress before being replaced. Composer popovers also declared `backdrop-filter` while
their ancestor was itself a Backdrop Root, so the filter could not sample the input or chat behind it.

### Changes

- Applied guidance is returned with the assistant message history and merged with live Run events by event ID.
  It is rendered as a compact user-side guidance block and therefore survives refresh and SSE reconnects.
- The first model response after guidance must explicitly confirm that the new direction took effect. That
  response bypasses the ordinary ten-success milestone interval and is persisted as `引导已生效`.
- Unclassified continued model prose is no longer projected into the visible conversation. The compact live
  row uses the persisted Run activity; only verified milestone notes and the classified final answer enter the
  chat, eliminating transient micro-updates.
- The composer glass surface now lives on a background-only pseudo-element. Removing the ancestor isolation
  lets Add/Skills, model, thinking, permission, context, approval, and queued-guidance glass sample the content
  behind them. Their translucent surface and blur are defined once instead of through competing overrides.
- Full-screen modals use the shared blurred backdrop again. The task-detail backdrop keeps a dedicated stable
  compositor layer so streaming task/chat updates do not recreate or blank the blur.

### Plan review

- The first blur check was invalid: it asserted the computed CSS property and captured a panel over mostly
  empty space. A user screenshot proved that no visual blur existed. The corrected browser scenario places a
  named sentinel directly behind the Add/Skills panel and screenshots the overlap; the sentinel is no longer
  legible through the panel. Permission and full-screen modal screenshots were reviewed separately.
- Guidance remains a dynamic-tail input and a Run event. No event bus, new Run type, ToolSpec change, system
  prompt mutation, fallback path, or CLI change was introduced.
- Message history loads all guidance events for the returned Runs in one query; it does not add per-message
  database reads.

### Verification

- Backend and benchmark full regression: 577 tests passed, including the canonical static-prefix guards.
- Frontend full regression: 30 files / 132 tests passed; Knip passed.
- Real-stack responsive browser E2E passed. Add/Skills-over-text, permission-over-input, and full-screen modal
  screenshots were reviewed in `output/playwright/guidance-glass-fixed`.
- CLI files were not changed.

## Step 7 — Consistent composer glass and chronological guidance turns

### Why

Composer surfaces still used three visual recipes: the input used the shared 18px glass filter, popovers used
24px with a denser fill, and the queued-guidance strip used 14px with a darker 70% fill. Applied guidance was
also rendered before the entire assistant Run, although its RunEvent ID records the exact point at which it
entered the running conversation.

### Changes

- Input, Add/Skills, model, thinking, permission, context, approval, and queued-guidance surfaces now consume
  the same `--glass-surface` and `--glass-filter` values. Borders and shadows remain intentionally distinct to
  communicate elevation without changing blur density.
- Browser regression compares each popover's computed background and filter directly with the input surface;
  it no longer duplicates a hard-coded blur number.
- Historical guidance and live `guidance_applied` events are merged by event ID and sorted with the Run trace.
  Guidance cuts the surrounding tool groups and renders as a new right-aligned bubble at that boundary.
- Live tool projection now takes only the trailing tools after the latest non-tool boundary and renders them
  after the chronological timeline. Earlier tools cannot jump across a guidance or compaction event.

### Review

- No backend schema, event bus, Run type, static-prefix input, or CLI code changed. The existing persisted
  guidance event is sufficient to reconstruct placement after refresh.
- Removed the old message-header guidance projection instead of maintaining two render paths. Multiple live
  and historical copies of the same event are deduplicated by ID.

### Verification

- Frontend: 30 files / 132 tests passed; ESLint, Knip, and production build passed.
- Real-stack responsive E2E passed with exact glass-style equality checks and refreshed screenshots in
  `output/playwright/glass-consistency`.
- A timeline test verifies `tool before → guidance bubble → tool after` document order and history/SSE
  deduplication.

## Step 8 — Recoverable model progress and correct live Shell presentation

### Why

The compact Run row discarded every completed `continued` model response, so refreshing an active conversation
left only a generic tool counter even though the durable Run events still contained the model's latest work
summary. Live Shell duration also parsed the backend's naive UTC timestamp as local time, adding exactly eight
hours in the Asia/Shanghai UI. The trailing live-tool wrapper had introduced an extra inset panel around Shell.

### Changes

- The Run row now projects only completed `continued` responses as one stable, replaceable progress line. It is
  rebuilt from persisted events after refresh and never renders token deltas as chat messages.
- Removed the streaming caret and its animation completely; the UI no longer simulates character-by-character
  output.
- Naive backend event timestamps are interpreted as UTC, so live Shell duration begins at the real elapsed
  second instead of 28,800 seconds later.
- Live tools retain their chronological position but use the same flat presentation as completed tool rows;
  the extra border, tinted inset, and indentation were removed.
- Shell output strips terminal control sequences before display while leaving the stored artifact unchanged.

### Review

- The progress implementation reuses durable assistant stream events; it adds no polling, fallback state,
  backend event, or static-prefix content.
- Only completed model phases update the progress line. Formal answers still use the ordinary stream snapshots;
  no synthetic typing marker is rendered.
- CLI files were not changed.

## Step 9 — One durable follow-up slot across queue and guidance

### Why

The previous three-row FIFO allowed multiple future intents to accumulate while the current Run was still
changing. The revised interaction requires exactly one outstanding message: it may remain queued or be
converted into guidance, but a second submission must wait until that slot is durably released.

### Changes

- Queue and steer now share one backend slot. A second create returns `409 FOLLOWUP_SLOT_OCCUPIED` while any
  row is pending or editing, including guidance that has been accepted but not yet applied.
- Steering no longer disappears optimistically in the Web UI. The connected row changes to “waiting to
  apply”, loses unsafe edit/delete actions, and survives refresh through the existing follow-up API.
- The slot is released by the existing boundary acknowledgement that inserts guidance into the dynamic tail
  and records `guidance_applied`. The live event triggers an immediate queue refresh; no polling or new event
  transport was added.
- The Composer remains editable while the slot is occupied, but submit is disabled across the brief idle-to-
  promotion handoff as well as during an active Run. The draft is preserved until the prior item is handled.
- The real Harness task now exercises the new sequence: single-slot rejection, guidance application, a queued
  item recalled for attachment/reference editing, promotion, then the next item. Its oracle no longer expects
  three simultaneously cached rows.

### Plan review

- The first UI guard was scoped only to an active Run. Review found a race after the Run ended but before the
  worker promoted its queued item; the guard now follows the durable row itself and prevents a parallel manual
  Run in that interval.
- Guidance continues to enter only the dynamic context tail. Static prefix construction, tool schemas, Run
  types, and checkpoint format are unchanged.
- Existing consumed rows remain audit history. No migration silently deletes older user messages.
- CLI files and CLI-specific documentation were not changed.

### Verification

- Backend plus benchmark regression: 577 tests passed; Ruff passed. The suite includes guidance exactly-once,
  restart safety, static-prefix hash stability, waiting-task/approval steering, and the updated Harness oracle.
- Frontend regression: 30 files / 135 tests passed; ESLint, Knip, and production build passed.
- The isolated real-stack Playwright layout scenario passed. The user's running instance was inspected only up
  to its login screen; its changed administrator password and data were not reset for testing.

## Step 10 — Honest long-task Harness instrumentation and refresh regression

### Why

The first real LLM benchmark scored 0.89, but its missing runtime-task evidence was not a product failure. The
model removed the visible `time.sleep(35)` while expanding the integration tests, and the hook mistook the
resulting 0.05-second foreground test for a long task. That made the task-delivery portion of the score invalid.

### Changes

- The artificial delay now belongs to the Harness test configuration rather than the business integration
  test. The isolated server uses a one-second foreground-yield boundary and a three-second session delay, so
  the same process crosses the background boundary without wasting API time or approaching command timeout.
- The hook no longer trusts a `tool_started` title. It proceeds only after a real `shell_join` RuntimeTask whose
  persisted execution plan contains the integration-test command.
- Added a full ChatPanel refresh regression: an active Run reloads its persisted completed stage summary and
  does not project that text as a transient assistant chat message.

### Review

- The benchmark prompt remains outcome-oriented and contains no instruction to poll, wait, steer, queue, or
  edit a particular file. Runtime behavior remains a Harness/product decision.
- The accelerated foreground boundary is confined to the isolated benchmark server and does not change
  production defaults, model context, or the static prefix.
- A write-classified test command owns the workspace lock. The oracle therefore verifies automatic terminal
  delivery and absence of repeated task polling; it does not require a conflicting edit merely to claim that
  the model did work while waiting. This matches the rule that the model may wait when no compatible work
  remains.
- No typing cursor, stream-delta text, CLI code, event bus, or fallback path was added.

### Verification

- Backend and benchmark regression: 578 tests passed; Ruff passed.
- Frontend regression: 30 files / 136 tests passed; ESLint, Knip, and production build passed.
- The real MiMo run produced persisted `shell_join` tasks, automatic `runtime_task_delivered` events, zero
  `task_status` polling, one-slot rejection, guidance acknowledgement, sequential promotion, and a stable
  static-prefix hash. Regrading that evidence with the corrected protocol oracle gives 0.831667; only the LLM's
  partner mapping and release-report quality checks fail, and both remain visible rather than being waived.

## Step 11 — Verified file-version continuity and scenario-wide metrics

### Why

The DS4 follow-up Run attempted three exact edits using file contents retained from the preceding Run. The
runtime rejected them because each new Run started with an empty version ledger, even though the same branch's
context still contained the successful reads and edits. The benchmark summary then hid those recovered errors
because it counted only the initial Run.

### Changes

- A new Run restores successful `read_file` and `edit_file` hashes from earlier visible Runs in the same
  conversation branch and workspace. Existing patch-time SHA validation remains authoritative, so an external
  change still fails with `RESOURCE_CHANGED` instead of being overwritten.
- Absolute external paths are not inherited. Reverted Runs, other branches, other workspaces, failed tool calls,
  and later messages are excluded.
- The fixed `edit_file` contract now explains that an unchanged receipt from the same branch remains valid in a
  follow-up Run.
- The ProvenAct scenario hook exposes all promoted Run IDs. Case metrics, event counts, token usage, tool totals,
  and tool-error breakdowns now include every Run in the scenario rather than only the initiating Run.

### Review

- No database migration, fallback edit path, implicit content overwrite, or static-prefix event was added.
- The release updates the fixed tool-schema snapshot once. Runtime file receipts stay exclusively in
  `ToolLoopState`; they never enter the static prompt or tool schema, so calls within a Run keep one Prefix Hash.
- Version continuity reuses hashes already persisted in audited tool results. A stale inherited hash is rejected
  by the existing atomic patch check.
- Prompt rounds passed to the oracle remain unchanged while the saved case trace and report include all measured
  Runs.

### Verification

- Full backend and benchmark regression: 580 tests passed. After clarifying the fixed ToolSpec wording, Ruff and
  31 focused tests passed, including the refreshed canonical-prefix snapshot, unchanged cross-Run edit,
  stale-file rejection, promoted-Run error aggregation, and multi-Run token accounting.

## Step 12 — Natural guidance turns and answer-stream restoration

### Why

Internal event labels leaked into chat as literal headings such as “引导已生效” and “阶段进展”. A prior
progress-line change also suppressed every answer delta, although only interim stage summaries were meant to
wait for completion.

### Changes

- Guidance and progress keep their existing internal event types but no longer persist or render artificial
  status titles. The first response after guidance must naturally state the adjusted scope or direction.
- Formal assistant answers once again project each persisted full stream snapshot immediately. A completed
  `continued` phase is still removed from the answer area and shown as one stable progress summary.
- No cursor glyph or typing animation is appended to streamed text.

### Review

- The SSE event schema, Run type, dynamic-tail guidance insertion, and static-prefix construction are unchanged.
- “Static-prefix stability” is a within-Run caching guarantee: a Run keeps one fixed prompt/tool snapshot and
  Prefix Hash. A release may intentionally revise fixed prompt or ToolSpec wording and refresh its canonical
  regression snapshot; it does not have to preserve old wording forever.
- No CLI file, fallback projection, or second streaming path was added.

### Verification

- Guidance/stream focused regression: 34 backend tests and 39 frontend tests passed; Ruff and targeted ESLint
  passed.
- The final full regression passed: 580 backend/benchmark tests and 138 frontend tests, plus ESLint, Knip, and
  the production build.

## Step 13 — Bottom-jump visibility and stacking

### Why

Opening a tool-details row forced the bottom-jump control visible without measuring the viewport, and the
control lived inside the Composer's stacking context. It could therefore cover context/configuration popovers
and remain visible at the follow threshold.

### Changes

- Detail expansion now waits for layout, measures the real scroll position, and shows the control only when the
  viewport is outside the existing 80-pixel follow threshold.
- The control is a sibling below the Composer in the dock stacking order. Composer menus and approval controls
  stay above it without increasing global z-index values.
- The threshold boundary is treated as following the latest content, matching resize and manual-scroll logic.

### Review

- The existing scroll hook, button, and smooth-jump behavior are reused. No observer, timer loop, or duplicate
  scroll state was added.
- The change is Web-only; CLI files remain untouched.

### Verification

- Scroll and ChatPanel regression: 18 tests passed; targeted ESLint passed.
- The user completed the real-page check and confirmed the corrected streaming and interaction behavior.

## Step 14 — Explicit progress/final stream routing and foldable live tools

### Why

The model API exposes text snapshots before its eventual tool-call decision. Without an explicit channel, the
Web UI briefly projected tool-stage prose as an answer and could only retract it after the response finished as
`continued`. Running tools were also removed from their disclosure group and pinned below it, so the group
could not hide every Shell row.

### Changes

- The dynamic runtime progress instruction now reserves an internal final-answer marker. Marked text snapshots
  are stripped and streamed as formal answer text; unmarked tool-stage snapshots update only the Run summary.
  Neither the marker nor tool-stage prose is persisted as assistant message content.
- Known ledger-answer generation declares the answer channel directly and retains normal streaming.
- Running tools stay in the same nested `details` group as completed tools, including their live elapsed time and
  output. Collapsing “工具详情” therefore hides the entire tool block.
- Removed the now-unused pinned-live-tool CSS.

### Review

- The marker instruction is a dynamic Run head input, not part of the static prefix. Prefix Hash construction,
  tool schemas, SSE event names, and stored conversation history are unchanged.
- The latest observed `find_files(path=".", glob="*")` was a real model call used to verify that the workspace
  was empty before CUDA environment checks. It was not injected by the Harness, so the useful tool remains.
- No replay animation, timing heuristic, fallback stream, new Run type, event bus, or CLI change was added.

### Verification

- Focused routing and disclosure regression passed: 55 backend tests and 38 frontend tests, followed by the
  post-review 29 backend and 22 frontend checks; Ruff and targeted ESLint passed.
- Full regression passed: 581 backend/benchmark tests and 139 frontend tests. Knip and the production build
  also passed.
- A minimal real OpenCode DeepSeek V4 Flash xhigh probe produced seven streamed snapshots, all routed as
  `answer`; the stored/returned text contained no internal marker and the model requested no tools.

## Step 15 — Bounded Shell output viewport

### Why

Expanded Shell output grew with the complete command log and could occupy most of the conversation viewport.

### Changes

- The output `pre` keeps its existing wrapped terminal text but is capped at `min(320px, 40vh)`.
- Longer output scrolls inside the Shell card with contained overscroll, a stable scrollbar gutter, and the
  existing thin-scrollbar visual language.

### Review

- Only the output viewport scrolls; the Shell heading, outer tool disclosure, output loading, and artifact
  behavior are unchanged.
- No JavaScript state, output truncation, fallback layout, or CLI code was added.

### Verification

- The 15 RunDisclosure tests, full frontend ESLint, and the production build passed.

## Step 16 — Safe reconnect for interrupted model response bodies

### Why

Run `b6f1145d-88ce-4ed1-891a-a4ef26fc61fb` completed its Shell discovery and four file edits, then the next
model stream ended before its first visible delta with `peer closed connection without sending complete
message body (incomplete chunked read)`. OpenAI client retries cover request establishment, while the existing
stream loop only reconnected streams that ended normally but contained no response data.

### Changes

- A prematurely closed HTTP response body now shares the existing five-reconnect budget with empty streams.
- Reconnection is allowed only before any visible model text has been emitted. No tool decision is returned or
  executed until a stream completes, so the retry cannot duplicate a Shell command or file edit.
- Usage telemetry distinguishes `transport_stream_reconnects` from `empty_stream_reconnects`.

### Review

- The fix handles the concrete `httpx.RemoteProtocolError` from the failed Run. It does not broadly retry model,
  authentication, rate-limit, observer, or arbitrary application errors.
- Once visible response text exists, interruption remains an explicit failure instead of replaying a possibly
  different answer over content the user has already seen.
- Static-prefix construction, Run context, tool execution, Web streaming behavior, and CLI code are unchanged.
- Full regression exposed and fixed a stale benchmark call that still passed `base_url` to the now provider-only
  `provider_adapter` factory. This is a direct interface correction, not a benchmark fallback.

### Verification

- Model-client regressions cover a pre-delta interrupted body reconnect and the no-reconnect boundary after a
  visible delta.
- The focused model-client suite passed 14 tests; chat and tool-loop regression passed 51 tests.
- Final backend and benchmark regression passed 567 tests. Ruff and `git diff --check` passed.

## Step 17 — Stable task-panel layout and bounded scrolling

### Why

Task cards retained the global button `justify-content: center`; short commands therefore centered each card's
internal grid while long commands stretched it, producing inconsistent alignment. The panel also declared a
three-row grid even though its error row is optional, so the task list could occupy an unconstrained automatic
row instead of its scrollable row.

### Changes

- The panel now uses a vertical flex layout: its header and optional message keep natural height while the task
  list alone shrinks and scrolls within the existing panel height limit.
- Every card explicitly stretches one `minmax(0, 1fr)` content column. Its heading, command, and metadata have
  bounded widths; long text is clipped with the existing single-line ellipsis instead of leaving the card.
- The task list hides horizontal overflow and uses the same thin, contained vertical scrollbar styling as the
  workspace picker.

### Review

- Task data, polling, status delivery, detail modal, and stop behavior are unchanged.
- No JavaScript measurement, duplicate list, fallback layout, or CLI change was added.
- Post-review correction keeps every task card at its full three-row summary height. Only the list viewport
  shrinks when tasks accumulate; cards never collapse to make the list fit.

### Verification

- ConversationTasks regression passed 3 tests; the full frontend suite passed 139 tests.
- ESLint, Knip, `git diff --check`, and the production build passed.
- Automated in-app visual inspection was not claimed because the required browser-control entry point was not
  available in this session; the reported page remains the explicit manual visual check.

## Step 18 — Cursor-based task inspection and explicit terminal wait

### Why

`task_status` previously combined status inspection with a model-selected 0–30 second blocking delay. That
encouraged repeated polling without giving the model a stable position in the Shell output, while a deliberate
decision to stop doing unrelated work and wait for completion was not represented explicitly.

### Changes

- `task_status` now has two actions: `inspect` immediately returns output after a byte cursor, while `wait`
  requests that the existing tool loop park on an active `shell_join` task until its terminal notification.
- Task output decoding is shared by the model tool and the existing Web output endpoint. Large deltas retain the
  newest 32 KiB and report omitted bytes; invalid future cursors fail explicitly.
- Results include the next cursor, elapsed seconds, output age, and observation reason. Terminal elapsed time is
  fixed at the recorded finish time rather than continuing to grow.
- The generic after-tool hook now composes Skill activation with task waiting. The Skill transition also returns
  before opening a database session for every unrelated tool call.

### Review

- Waiting is allowed only for tasks associated with the current answer; detached services remain inspectable and
  cancelable but cannot suspend a Run.
- The Web task panel and its real-time output polling retain their existing API contract.
- No database table, event bus, compatibility fallback, Run type, frontend behavior, or CLI code was added.
- Milestone and urgent-content observation are intentionally deferred to the next step so this commit does not
  accept policy fields that it cannot yet honor.

### Verification

- Cursor decoding, UTF-8 boundaries, tail omission, invalid cursors, incremental status output, explicit waiting,
  and after-tool transition are covered by regression tests.
- The focused runtime-task and chat suites passed 38 tests. Ruff and `git diff --check` passed.

## Step 19 — One-shot selective Shell observation

### Why

Raw Shell output is useful to the user but most chunks are not worth another model request. Terminal-only waiting
also gives the model no way to ask for a meaningful milestone, an urgent error, or a prolonged silent period.

### Changes

- A `wait` request may attach milestone terms, urgent terms, a milestone cooldown, and a silence timeout. Terms
  use bounded case-insensitive substring matching rather than executable regular expressions.
- The active `shell_join` owns one in-memory watch. Urgent terms wake immediately; milestones wake once and honor
  the previous observation cooldown; silence timers reset on output. Each watch is consumed by its first event.
- The existing coalesced Shell output callback feeds the observer after the exact bytes have already been written
  to the artifact. The Web UI continues to read every raw chunk independently.
- A selected observation requeues an already parked Run. Events arriving in the narrow interval before parking
  are retained and rechecked after the checkpoint commit. If the process reaches terminal state in that interval,
  the Run is queued to consume the stronger terminal notification instead.

### Review

- Observation state is intentionally in memory: active processes do not survive a backend restart, and startup
  already converts their database records to `interrupted` terminal tasks.
- Pending intermediate observations are discarded when the task becomes terminal, so the model receives one
  terminal fact instead of a stale milestone followed by completion.
- Timers, cooldown state, and pending observations are removed at task termination or registry shutdown.
- No generic event bus, database migration, new Run state/type, frontend polling change, fallback, or CLI code was
  added.

### Verification

- Tests cover urgent one-shot wakeup, milestone cooldown, silence wakeup, invalid watch contracts, pre-park and
  terminal races, and real Shell-capture-to-observer wiring.
- Runtime task, notification, and observer regressions passed 23 tests; Ruff and `git diff --check` passed.

## Step 20 — Dynamic observation delivery and protocol v5

### Why

Waking a parked Run is insufficient unless the selected Shell fact is injected exactly once and only after the
tool-loop checkpoint is durable. The fixed prompt also still told the model to query a yielded command before
depending on it, reinforcing the polling behavior this change removes.

### Changes

- A selected observation now crosses the existing model boundary as a dynamic user message containing its reason,
  matched term, channel, bounded output delta, next byte cursor, and omitted-byte count.
- Observation IDs join terminal task IDs in the boundary acknowledgement callback. They are removed from the
  in-memory registry only after the updated tool-loop state has been persisted while the Run is still active.
- The tool-loop checkpoint records delivered observation IDs, preventing duplicate injection during the interval
  before acknowledgement. The observation message is appended after the fixed initial messages, so it cannot alter
  the Run's static prefix hash.
- Shell guidance now tells the model to finish non-conflicting work first, rely on automatic terminal delivery,
  inspect once only for a real decision, and explicitly wait when no other work remains.
- The finalized `task_status` Schema cuts the public tool protocol to v5; strict tool-loop checkpoints move to v7,
  and the canonical workspace/Web prefix snapshot is intentionally refreshed.

### Review

- Intermediate output is never copied into conversation history or a database table. It remains an ephemeral
  runtime fact; terminal outcomes retain the existing durable notification path.
- Terminal state supersedes an intermediate observation, and acknowledgement cannot consume either update after
  the target Run has ended.
- Boundaries with no observation avoid the additional task query.
- No static-prefix mutation inside a Run, compatibility branch, generic event bus, frontend change, or CLI code
  was added.

### Verification

- A dynamic-boundary regression proves selected output is injected once, acknowledged once, and leaves the initial
  prefix hash unchanged.
- Runtime tasks, notifications, API protocol, Plan prefix, follow-ups, chat streaming, and tool-loop regressions
  passed 97 tests. Ruff and `git diff --check` passed.

## Step 21 — Real selective-observation Harness Bench

### Why

The task-observation changes needed a real model-driven case where the model chooses how to investigate, repair,
and validate a production-like defect. A prompt that directly prescribed Shell, `task_status`, cursors, or
milestones would only test instruction following and would hide whether the harness itself encourages polling.

### Changes

- Added a tenant-settlement repair task with cross-tenant identity, out-of-order status, decimal arithmetic,
  rejection safety, and deterministic-order requirements. The user prompt states only the business outcome and
  release expectation; hidden checks own the detailed behavior.
- Release validation runs a real multi-second replay with low-value partition progress, one milestone, and a
  terminal marker outside the editable source tree. Runtime evidence records task delivery, observation choices,
  protocol version, and the static-prefix hash.
- The oracle accepts zero status queries as the correct choice for a short task. If the model elects to wait for
  intermediate output, it must use a selective watch; repeated or duplicate queries still lose credit.
- The completion hook now grades the latest replay attempt. This matters when the model diagnoses an environment
  error and successfully reruns validation instead of leaving the first failed attempt as the final evidence.

### Review

- The fixture prompt does not mention tools, Shell, waiting, cursors, milestones, or harness internals.
- Sleep and milestone behavior exist only in the immutable replay fixture, not in code the model is asked to fix.
- The benchmark does not require an otherwise unnecessary `task_status` call to obtain a perfect score.
- No production fallback, event bus, frontend behavior, static-prefix construction, or CLI code was added.

### Verification

- OpenCode Go `deepseek-v4-flash` at `xhigh` completed Run `20260804-142529-custom`: all business checks passed,
  13 tool calls had zero tool errors, both Shell joins used terminal delivery, and the model made zero
  `task_status` calls.
- The successful replay attempt ran for 7.6 seconds and contained both the checkpoint and terminal marker. The
  initial saved score was 0.9 because the first failed replay attempt was selected; replaying the corrected hook
  against the same immutable Run evidence produced a 1.0 oracle score without another model call.
- Benchmark unit tests passed 10 focused cases; full backend/benchmark regression passed 584 tests. Ruff,
  line-count review, and `git diff --check` passed.

## Step 22 — Clear compaction wording and focused context details

### Why

The completed compaction event exposed the internal Epoch implementation as if creation of an Epoch were the
user-facing outcome. The context popover also repeated totals and exposed tuning constants that do not help a
user decide where context is being spent or whether compaction is approaching.

### Changes

- Completed compaction events are titled `上下文压缩完成`; the Epoch remains internal metadata.
- Context details were reduced from 18 rows to eight useful values: system/tool definitions, Skills, semantic
  state, dialogue, historical tools, current tools, the plain-language compaction trigger, and main-Agent cache
  hit rate.
- Removed duplicate limits, safety/tool reserves, current-input totals, L3 target terminology, Generation, and
  Context Epoch from the popover. The existing used/remaining header and three-category summary stay unchanged.

### Verification

- Active-context backend tests passed 3 cases; the full frontend suite passed 139 tests.
- Frontend lint, production build, Ruff, and `git diff --check` passed.

## Step 23 — Synchronize completed background Shells into tool history

### Why

When a long Shell yielded to a `RuntimeTask`, the task owned the final exit code and log while the original
`ToolExecution` permanently retained its initial “still running” result. The task panel was correct, but opening
the Shell inside chat either showed the stale summary or failed to resolve the complete output.

### Changes

- Terminal tasks now update their original Shell execution with the real summary, duration, exit code, task
  identity, and log artifact. The log is registered once as the execution's context artifact.
- A terminal event referencing the same tool ID is appended, so the existing timeline replacement logic updates
  the visible Shell without a second frontend polling path.
- The initial-tool/terminal-task commit race is closed by rechecking the task after the initial Shell event is
  durable. If that event arrived later, a new terminal event becomes the final presentation.
- Restart and shutdown interruption use the same synchronization path. The tool-output endpoint resolves
  RuntimeTask logs by their owned run/call pair, so existing conversations created before this change can read
  their output without rewriting old rows.

### Review

- Nonzero command exits retain normal Shell semantics: the exit code is visible but is not misclassified as a
  tool-protocol failure. Timeouts, interruption, cancellation, and execution failures remain errors.
- RuntimeTask remains the source of truth for asynchronous execution; no UI output copy, extra interval, event
  bus, compatibility table, or CLI code was added.

### Verification

- Task completion, output API, restart interruption, task registry, cursor output, and Shell exit-status suites
  passed 30 focused tests.
- Full backend regression passed 553 tests. Ruff, line-count review, and `git diff --check` passed.

## Step 24 — Keep progress-only model turns running and enlarge paged tool evidence

### Why

Run `b1663fb3-793b-4119-a4c8-47a896667e04` stopped successfully after a long reasoning call even though the
only visible text was a stage announcement. The progress-stream split correctly kept that text out of the final
answer, but the tool loop still treated every non-empty, no-tool response as completion. Separately, the local
environment still overrode the single-tool projection budget to 8K tokens, while Artifact previews and output
pages exposed only 2K and 8K characters. Those character limits were unnecessarily tight for large Shell output
in 200K+ context profiles.

### Changes

- The stream parser carries its `pending`, `progress`, or `answer` classification into the tool-loop decision.
  A no-tool progress response closes only the ephemeral progress stream; it cannot complete the Run.
- The next decision after progress is required to call a provided tool. A second no-tool response is an explicit
  protocol error instead of another silent success. Formal answers still require the existing
  `<provenact-final-answer>` marker.
- The continuation changes only the request's tool choice and local loop state. It does not append the progress
  note to model messages or alter the Run's static-prefix content, ordering, or hash.
- Tool capacity is now consistently configurable as 12K tokens per projected result, 48K per batch, 8K
  characters for an inline Artifact preview, and 16K characters per `read_tool_output` page. Pagination tells the
  model to continue from the returned `next_offset`; the read tool retains a 64K hard page limit.
- `.env.example` documents all four settings, and the local `.env` uses the same values so the running backend no
  longer silently differs from code defaults.

### Review

- Large results still become Artifacts and are read page by page; no whole-output injection or context-size-based
  fallback was added.
- Empty responses, reasoning-only output exhaustion, tool-budget limits, cancellation, and boundary steering keep
  their existing terminal behavior.
- Production files remain below 600 lines. No frontend or CLI file changed.

### Verification

- A full-loop regression reproduces the failure sequence: unmarked progress with no tool, a required continuation
  tool call, then a marked final answer. It also verifies tool choices `auto -> required -> auto`.
- Configuration binding, Artifact projection, paged output, tool loop, and chat recovery passed 63 focused tests.
- The full backend regression passed 557 tests. Ruff and `git diff --check` passed.

## Step 25 — Canonical task watches and hide final-answer closing markers

### Why

Run `0796567c-5e9b-412a-a8ac-7afd5b3c7df7` supplied `error` and `Error` in the same selective task watch.
The validator correctly compared terms case-insensitively but rejected this harmless duplication, wasting a tool
round. The same Run also showed that a model can treat the routing marker as XML and append
`</provenact-final-answer>`; only the opening marker was removed, so the closing text reached streaming events and
the saved assistant message.

### Changes

- Task-watch terms are stripped, case-folded, and stably deduplicated. If a term appears in both milestone and
  urgent lists, the urgent classification wins, matching the observation engine's evaluation order.
- The answer stream removes a complete closing marker and any in-progress suffix of that marker before emitting a
  snapshot. The finalized decision uses the same parser, so the marker is absent from persisted messages.
- Runtime guidance now states that the routing marker is not XML and must not receive a closing tag.

### Review

- Empty watch conditions still fail validation; term counts, lengths, observation intervals, and silence bounds
  are unchanged.
- Only the exact runtime marker suffix is hidden. Ordinary answer text and the static prefix of an already-running
  Run are not rewritten.
- No frontend or CLI code changed.

### Verification

- Focused regressions cover duplicate/cross-category watch terms, partial closing-marker snapshots, finalized
  output, and complete chat-message persistence.
- The full backend regression passed 558 tests. Ruff and `git diff --check` passed.
- The affected completed Run's saved assistant message and two trailing answer snapshots were repaired in place by
  removing only the runtime closing-marker suffix; its answer text was unchanged.

## Step 26 — Do not force a tool after a progress-only completion attempt

### Why

Run `10d570ae-c7ca-430e-8b5b-3be34580e941` had already completed ten tools and produced the requested fixture.
Its fifth model decision returned an unmarked completion summary, so the runtime correctly kept the Run open. The
continuation was then incorrectly sent with `tool_choice=required`; when the sixth decision returned a properly
marked final answer without another tool, the shared first-round guard raised `模型未按要求在首轮调用工具` before
the answer route was evaluated. This produced a failed Run alongside a complete visible answer.

### Changes

- A progress-only, no-tool decision now continues with the Run's normal tool choice. The model may either call a
  useful tool or return a properly marked final answer on the next decision.
- `required` remains limited to the actual first decision of scopes that explicitly require a knowledge lookup or
  workspace reread. Progress continuation no longer shares that state or its first-round error.
- The regression now reproduces the real sequence: successful tool execution, unmarked completion summary, then
  a marked no-tool final answer. It verifies `auto -> auto -> auto` and successful completion.

### Review

- No prompt, message, tool Schema, static-prefix content, frontend, or CLI code changed.
- Repeated unmarked summaries still cannot complete a Run; normal round limits remain the bounded stop condition.
- Focused tool-loop, required-tool, stop, and direct-chat tests passed 33 cases.
- The full backend regression passed 558 tests. Ruff and the scoped diff check passed.
