import os
import shutil
import tempfile


TEST_DATA_DIR = tempfile.mkdtemp(prefix="local-rag-tests-")
os.environ["RAG_DATA_DIR"] = TEST_DATA_DIR
os.environ["RAG_RUN_BACKGROUND_WORKER"] = "false"
os.environ["RAG_RERANKER_PRELOAD"] = "false"


def pytest_sessionfinish(session, exitstatus):
    del exitstatus
    shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)
