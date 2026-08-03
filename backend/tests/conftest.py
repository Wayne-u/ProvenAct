import os
import shutil
import tempfile

import pytest


TEST_DATA_DIR = tempfile.mkdtemp(prefix="provenact-tests-")
os.environ["DATA_DIR"] = TEST_DATA_DIR
os.environ["WORKSPACE_SNAPSHOT_DIR"] = os.path.join(
    TEST_DATA_DIR,
    "workspace-snapshots",
)
os.environ["PRIVATE_STATE_DIR"] = os.path.join(TEST_DATA_DIR, "private-state")
os.environ["BACKGROUND_WORKER_ENABLED"] = "false"
os.environ["RAG_AUTO_START"] = "false"
os.environ["LOCAL_CHAT_ENABLED"] = "true"
os.environ["RAG_LOCAL_EMBEDDING_ENABLED"] = "true"


@pytest.fixture(autouse=True)
def allow_rag_requests(monkeypatch):
    from app.features.rag.runtime import rag_runtime

    async def ready() -> None:
        return None

    monkeypatch.setattr(rag_runtime, "wait_ready", ready)


def pytest_sessionfinish(session, exitstatus):
    del exitstatus
    shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)
