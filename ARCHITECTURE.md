# Project structure

## Backend

- `backend/app/main.py`: application assembly and global security middleware only.
- `backend/app/features/auth/`: administrator authentication and server-side sessions.
- `backend/app/features/rag/`: HTTP routes, retrieval and grounded chat.
- `backend/app/features/agent/`: persistent research tasks, read-only tools and Agent runner.
- `backend/app/ingestion.py`, `parsing.py`: document pipeline services, kept independent from product features.
- `backend/app/models.py`, `schemas.py`: shared persistence and API contracts.
- `backend/tests/`: API, security, retrieval, ingestion and integration tests.

New product capabilities should be added under `backend/app/features/<feature>/` and exposed through a small router. An Agent capability can later live in `features/agent/` without coupling it to document ingestion or authentication.

## Frontend

- `frontend/src/app/`: application shell, routes and global styles.
- `frontend/src/features/`: feature-owned UI and state. Authentication is isolated here.
- `frontend/src/shared/`: API transport and shared contracts.
- `frontend/src/test/`: UI tests.

The frontend Agent task center lives in `features/agent/` and consumes shared API contracts. Future Agent types should remain separate features rather than adding feature state to the application shell.
