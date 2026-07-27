from __future__ import annotations

import os
from pathlib import Path


def resource_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.resolve(strict=False))))
