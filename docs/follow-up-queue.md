# Web Follow-up Queue and Run Guidance

This document records the implementation and verification of queued Web messages and active-run guidance. The CLI is explicitly outside this change.

## Backend

- Background `shell_join` completion is delivered at model decision boundaries. Compatible work can continue; conflicting workspace tools fail immediately with `WORKSPACE_BUSY`.
- `conversation_followups` stores a strict FIFO position, branch, model-facing content, the original Composer text, positioned `@` tokens, structured references, model/thinking/permission snapshot, selected skill, and lifecycle state.
- `followup_attachments` owns queued attachment metadata while sharing the content-addressed message blob store.
- A conversation accepts at most three pending/editing queue entries and at most one editing entry. Editing pauses promotion without changing the server copy until save.
- The worker promotes the oldest pending entry into a normal `ConversationRun` only when the conversation is idle. Creation and consumption commit together.
- Steering converts an existing queue entry into guidance for the current Run. Waiting runs resume, pending approvals are superseded, and the Run's original configuration remains unchanged.
- Guidance is appended only to dynamic context. A checkpoint-before-ack protocol prevents both loss and duplicate application across restart windows.
- Context rollback removes unconsumed entries from the abandoned branch. Conversation clearing and deletion include queued attachment blobs.

## Verification log

- Task-blocking stage: 83 focused tests passed; committed as `1610d0c`.
- Queue/guidance stage: 534 backend tests passed, including eight dedicated follow-up tests.

## Pending Web work

- Connected queue rows above the Composer.
- Queue, steer, recall-edit, cancel-edit, and delete interactions.
- Mixed local/stored attachment drafts.
- Run-time model, thinking, and permission controls without Composer blocking.
- Browser-based full-flow acceptance.
