from __future__ import annotations

import atexit
import os

import numpy as np

from ...core.config import get_settings


_model = None
_registered = False


def _register_worker() -> None:
    global _registered
    if _registered:
        return
    _registered = True
    path = get_settings().log_dir / "reranker-worker.pid"
    pid = str(os.getpid())
    path.write_text(pid, encoding="utf-8")

    def cleanup() -> None:
        if path.exists() and path.read_text(encoding="utf-8").strip() == pid:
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
