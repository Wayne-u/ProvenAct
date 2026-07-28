from __future__ import annotations

import multiprocessing
import os
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor

os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from ...core.config import get_settings
from .reranker_worker import score as score_in_worker


def _available_commit_bytes() -> int | None:
    if os.name != "nt":
        return None
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("memory_load", ctypes.c_ulong),
            ("total_physical", ctypes.c_ulonglong),
            ("available_physical", ctypes.c_ulonglong),
            ("commit_limit", ctypes.c_ulonglong),
            ("available_commit", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong),
            ("available_virtual", ctypes.c_ulonglong),
            ("available_extended_virtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 0
    return int(status.available_commit)


def _commit_error(available: int, required: int, component: str) -> MemoryError:
    return MemoryError(
        f"Windows 可提交内存仅 {available / 1024**3:.1f}GB，"
        f"安全加载 {component} 至少需要 {required / 1024**3:.1f}GB；"
        "请启用或扩大系统页文件后重试"
    )


class LocalReranker:
    def __init__(
        self,
        model_name: str,
        device: str,
        batch_size: int,
        cuda_memory_fraction: float,
        gpu_min_commit_bytes: int,
        idle_timeout_seconds: int,
        commit_available: Callable[[], int | None] = _available_commit_bytes,
    ):
        self.model_name = model_name
        self.device = device
        self.batch_size = batch_size
        self.cuda_memory_fraction = cuda_memory_fraction
        self.gpu_min_commit_bytes = gpu_min_commit_bytes
        self.idle_timeout_seconds = idle_timeout_seconds
        self.commit_available = commit_available
        self._executor: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()
        self._unload_timer: threading.Timer | None = None
        self._timer_generation = 0

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        with self._lock:
            if self._executor is None:
                available = self.commit_available()
                if available is not None and available < self.gpu_min_commit_bytes:
                    raise _commit_error(available, self.gpu_min_commit_bytes, "reranker")
            try:
                if self._executor is None:
                    self._executor = ProcessPoolExecutor(
                        max_workers=1,
                        mp_context=multiprocessing.get_context("spawn"),
                    )
                values = self._executor.submit(
                    score_in_worker,
                    self.model_name,
                    self.device,
                    self.batch_size,
                    self.cuda_memory_fraction,
                    query,
                    texts,
                ).result()
            except Exception:
                self._cancel_timer_locked()
                self._shutdown_worker_locked()
                raise
            self._schedule_idle_locked()
            return values

    def unload(self) -> None:
        with self._lock:
            self._cancel_timer_locked()
            self._shutdown_worker_locked()

    def warmup(self) -> None:
        self.score("模型预热", ["模型预热"])

    def _cancel_timer_locked(self) -> None:
        self._timer_generation += 1
        if self._unload_timer is not None:
            self._unload_timer.cancel()
            self._unload_timer = None

    def _schedule_idle_locked(self) -> None:
        self._cancel_timer_locked()
        if self.idle_timeout_seconds <= 0:
            return
        generation = self._timer_generation
        self._unload_timer = threading.Timer(
            self.idle_timeout_seconds,
            self._unload_if_idle,
            args=(generation,),
        )
        self._unload_timer.daemon = True
        self._unload_timer.start()

    def _unload_if_idle(self, generation: int) -> None:
        with self._lock:
            if generation != self._timer_generation:
                return
            self._unload_timer = None
            self._shutdown_worker_locked()

    def _shutdown_worker_locked(self) -> None:
        if self._executor is None:
            return
        executor = self._executor
        self._executor = None
        executor.shutdown(wait=True, cancel_futures=True)


settings = get_settings()
reranker = LocalReranker(
    settings.rag_reranker_model,
    settings.rag_reranker_device,
    settings.rag_reranker_batch_size,
    settings.rag_reranker_cuda_memory_fraction,
    int(settings.rag_reranker_gpu_min_commit_gb * 1024**3),
    settings.rag_reranker_idle_timeout_seconds,
)
