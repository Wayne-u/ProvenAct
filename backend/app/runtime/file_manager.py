from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def reveal_in_file_manager(path: Path, *, select_file: bool = False) -> None:
    resolved = path.resolve(strict=True)
    if sys.platform == "win32":
        argument = f"/select,{resolved}" if select_file else str(resolved)
        subprocess.Popen(["explorer.exe", argument])
    elif sys.platform == "darwin":
        command = (
            ["open", "-R", str(resolved)] if select_file else ["open", str(resolved)]
        )
        subprocess.Popen(command)
    else:
        target = resolved.parent if select_file else resolved
        subprocess.Popen(["xdg-open", str(target)])
