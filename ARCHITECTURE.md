# RAG v2 architecture

The runtime has no v1 retrieval compatibility path. Retrieval is scoped in SQLite first, then executed against the v2 LanceDB child table:

```text
folder ids -> document ids -> query plan -> Vector + FTS -> RRF
           -> rerank -> deduplicate/source coverage -> parent expansion
           -> task budget -> grounded answer and citations
```

Every knowledge base owns a `children_v2` table for Vector/FTS candidates and a `parents_v2` table for contextual expansion. Folder membership remains normalized in SQLite, so moving or multi-classifying a document never rebuilds vectors.

## Backend

- `backend/app/main.py`: application assembly and global security middleware only.
- `backend/app/features/auth/`: administrator authentication and server-side sessions.
- `backend/app/features/rag/`: HTTP routes, retrieval and grounded chat.
- `backend/app/features/agent/`: persistent research tasks, read-only tools and Agent runner.
- `backend/app/ingestion.py`, `parsing.py`, `chunking.py`: type-aware parsing and parent/child indexing.
- `backend/app/features/rag/folders.py`: folder hierarchy, descendants and document scope resolution.
- `backend/app/migrate_v2.py`: one-way v2 rebuild, capped at 30 initial Zotero documents.
- `backend/app/models.py`, `schemas.py`: shared persistence and API contracts.
- `backend/tests/`: API, security, retrieval, ingestion and integration tests.

Product capabilities belong under `backend/app/features/<feature>/` and are exposed through a small router. Agent tools receive an immutable list of folder IDs and cannot read documents outside it.

## Frontend

- `frontend/src/app/`: application shell, routes and global styles.
- `frontend/src/features/`: feature-owned UI and state. Authentication is isolated here.
- `frontend/src/shared/`: API transport and shared contracts.
- `frontend/src/test/`: UI tests.

The frontend Agent task center lives in `features/agent/` and consumes shared API contracts. Future Agent types should remain separate features rather than adding feature state to the application shell.
