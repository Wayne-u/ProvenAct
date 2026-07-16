from __future__ import annotations

import os
import sys
from pathlib import Path


def python_executable(project: Path) -> str:
    candidates = (
        project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
        project / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
    )
    return str(next((item for item in candidates if item.is_file()), Path(sys.executable)))
