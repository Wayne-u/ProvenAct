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
- `backend/app/features/research/`: planner, bounded parallel researchers, reviewers, and writer.
- `backend/app/features/tools/` and `backend/app/runtime/`: scoped knowledge tools, context budgets,
  shared tool execution, inference coordination and background work. Local research uses the same
  flow with concurrency fixed to one.
- `backend/app/migrations/file_management.py`: offline, idempotent file-management migration.

Product capabilities belong under `backend/app/features/<feature>/` and expose a focused router. Knowledge tools receive immutable scope identifiers and cannot read documents outside the selected scope.

## Frontend

- `frontend/src/app/`: application shell and route assembly.
- `frontend/src/features/`: feature-owned UI and state.
- `frontend/src/shared/`: API transport and shared contracts.
- `frontend/src/test/`: UI tests.

File-management state should remain in its feature module rather than expanding the application shell.
