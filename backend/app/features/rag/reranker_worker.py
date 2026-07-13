from __future__ import annotations

import numpy as np


_model = None


def score(
    model_name: str,
    device: str,
    batch_size: int,
    cuda_memory_fraction: float,
    query: str,
    texts: list[str],
) -> list[float]:
    global _model

    use_cuda = device.startswith("cuda")
    if use_cuda:
        import torch

        torch.cuda.set_per_process_memory_fraction(cuda_memory_fraction)
    try:
        if _model is None:
            from sentence_transformers import CrossEncoder

            options = {"max_length": 512}
            if use_cuda:
                options["model_kwargs"] = {
                    "torch_dtype": torch.float16,
                    "low_cpu_mem_usage": True,
                }
            _model = CrossEncoder(model_name, device=device, **options)
        elif use_cuda:
            _model.model.to(device)
        values = _model.predict(
            [(query, text) for text in texts],
            batch_size=batch_size,
            show_progress_bar=False,
        )
        return [float(value) for value in np.asarray(values).reshape(-1)]
    finally:
        if use_cuda and _model is not None:
            _model.model.to("cpu")
            torch.cuda.empty_cache()
