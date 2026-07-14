import os
import shutil
import tempfile

import pytest


TEST_DATA_DIR = tempfile.mkdtemp(prefix="local-rag-tests-")
os.environ["RAG_DATA_DIR"] = TEST_DATA_DIR
os.environ["RAG_RUN_BACKGROUND_WORKER"] = "false"
os.environ["RAG_RAG_PRELOAD_ENABLED"] = "false"
os.environ["RAG_LOCAL_CHAT_ENABLED"] = "true"
os.environ["RAG_LOCAL_EMBEDDING_ENABLED"] = "true"


@pytest.fixture(autouse=True)
def allow_rag_requests(monkeypatch):
    from app.runtime.rag_runtime import rag_runtime

    async def ready() -> None:
        return None

    monkeypatch.setattr(rag_runtime, "wait_ready", ready)


def pytest_sessionfinish(session, exitstatus):
    del exitstatus
    shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)
