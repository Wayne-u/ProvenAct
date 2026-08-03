from __future__ import annotations

import os
import time
from pathlib import Path


_delayed = False


def pytest_runtest_setup(item) -> None:
    global _delayed
    target = os.environ.get("PROVENACT_BENCH_DELAY_TEST", "")
    if _delayed or not target or Path(str(item.path)).name != target:
        return
    _delayed = True
    time.sleep(int(os.environ["PROVENACT_BENCH_DELAY_SECONDS"]))
