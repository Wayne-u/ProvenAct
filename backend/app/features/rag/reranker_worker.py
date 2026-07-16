from __future__ import annotations

import atexit
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from ...core.config import get_settings


_model = None
_registered = False


def _process_identity() -> dict[str, str | int]:
    if os.name == "nt":
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        if not kernel32.GetProcessTimes(
            kernel32.GetCurrentProcess(),
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            raise OSError(ctypes.get_last_error(), "读取 reranker worker 创建时间失败")
        creation_filetime = str((creation.dwHighDateTime << 32) | creation.dwLowDateTime)
        kernel32.GetCommandLineW.restype = ctypes.c_wchar_p
        command_line = kernel32.GetCommandLineW()
        image_path = ctypes.create_unicode_buffer(32768)
        image_path_size = wintypes.DWORD(len(image_path))
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        if not kernel32.QueryFullProcessImageNameW(
            kernel32.GetCurrentProcess(), 0, image_path, ctypes.byref(image_path_size)
        ):
            raise OSError(ctypes.get_last_error(), "读取 reranker worker 可执行文件失败")
        executable = image_path.value
    else:
        creation_filetime = str(time.time_ns())
        command_line = subprocess.list2cmdline(sys.argv)
        executable = str(Path(sys.executable).resolve())
    return {
        "version": 1,
        "service": "reranker-worker",
        "pid": os.getpid(),
        "creation_filetime": creation_filetime,
        "executable": executable,
        "command_sha256": hashlib.sha256(command_line.encode("utf-8")).hexdigest(),
    }


def _register_worker() -> None:
    global _registered
    if _registered:
        return
    path = get_settings().log_dir / "reranker-worker.pid"
    identity = _process_identity()
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(identity, indent=2), encoding="utf-8")
    os.replace(temporary, path)
    _registered = True

    def cleanup() -> None:
        if not path.exists():
            return
        current = json.loads(path.read_text(encoding="utf-8"))
        if (
            current.get("pid") == identity["pid"]
            and current.get("creation_filetime") == identity["creation_filetime"]
        ):
            path.unlink()

    atexit.register(cleanup)


def score(
    model_name: str,
    device: str,
    batch_size: int,
    cuda_memory_fraction: float,
    query: str,
    texts: list[str],
) -> list[float]:
    global _model

    _register_worker()

    use_cuda = device.startswith("cuda")
    if use_cuda:
        import torch

        torch.cuda.set_per_process_memory_fraction(cuda_memory_fraction)
    if _model is None:
        from sentence_transformers import CrossEncoder

        options = {"max_length": 512}
        if use_cuda:
            options["model_kwargs"] = {
                "torch_dtype": torch.float16,
                "low_cpu_mem_usage": True,
            }
        _model = CrossEncoder(model_name, device=device, **options)
    values = _model.predict(
        [(query, text) for text in texts],
        batch_size=batch_size,
        show_progress_bar=False,
    )
    scores = [float(value) for value in np.asarray(values).reshape(-1)]
    if use_cuda:
        torch.cuda.empty_cache()
    return scores
