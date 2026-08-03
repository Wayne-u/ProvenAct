# Follow-up Queue and Run Guidance

This document records the implementation and verification of queued messages and active-run guidance shared by Web and CLI clients.

## Backend

- Background `shell_join` completion is delivered at model decision boundaries. Compatible work can continue; conflicting workspace tools fail immediately with `WORKSPACE_BUSY`.
- `conversation_followups` stores the branch, model-facing content, original Composer text, positioned `@` tokens, structured references, model/thinking/permission snapshot, selected skill, and lifecycle state.
- References are resolved when a row is queued or saved, so a permanently invalid scope cannot stall promotion.
- `followup_attachments` owns queued attachment metadata while sharing the content-addressed message blob store.
- A conversation has one shared pending/editing slot across queue and steer modes. Converting a queued message to guidance keeps the slot occupied until the Run boundary durably applies it. Editing pauses promotion without changing the server copy until save.
- The worker promotes the oldest pending entry into a normal `ConversationRun` only when the conversation is idle. Creation and consumption commit together.
- Steering converts an existing queue entry into guidance for the current Run. Waiting runs resume, pending approvals are superseded, and the Run's original configuration remains unchanged.
- Guidance is appended only to dynamic context. A checkpoint-before-ack protocol prevents both loss and duplicate application across restart windows.
- Context rollback removes unconsumed entries from the abandoned branch. Conversation clearing and deletion include queued attachment blobs.

## Verification log

- Task-blocking stage: 83 focused tests passed; committed as `1610d0c`.
- Queue/guidance stage: 534 backend tests passed, including eight dedicated follow-up tests.
- Web queue/edit stage: frontend lint, production build, and 127 tests passed; committed as `668dfd1`.
- The live Harness flow now verifies single-slot rejection, durable guidance release, editing pause, mixed stored/new attachments, sequential promotion, configuration snapshots, and static-prefix stability.

## Web

- The single queue row connects directly above the Composer with steer, recall-edit, and delete actions. After steering it remains visible as “waiting to apply”; the next submission unlocks on the durable `guidance_applied` event.
- Editing restores positioned mentions and stored attachments; saving reuses retained blobs and uploads only new files.
- Model, thinking, and permission controls remain live during a Run and queue entries capture the visible values.

## CLI

- While a Run is active, `Enter` queues a normal Composer submission instead of starting a parallel Run. The Composer, slash menu, model, thinking, and permission controls stay responsive.
- Compact queue rows remain directly above the Composer. `/queue` opens the keyboard manager: arrows cycle, `E` recalls an item for editing, `G` steers the active Run, and `Ctrl+D` deletes.
- Stored attachments and references are restored during editing. `Ctrl+X` cancels the edit without replacing the server copy.
- The CLI polls the queue only while the conversation is idle. When an item is promoted, it reloads context and attaches to the promoted Run automatically.
- During approval, `Tab` switches between the approval choices and the queue Composer. Composer focus collapses the approval card so slash completion remains visible; steering supersedes the pending approval.
