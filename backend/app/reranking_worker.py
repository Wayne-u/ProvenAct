from __future__ import annotations

import json
import sys

import numpy as np
import torch
from sentence_transformers import CrossEncoder


def main() -> None:
    payload = json.load(sys.stdin)
    model = CrossEncoder(
        payload["model_name"],
        device=payload["device"],
        model_kwargs={"torch_dtype": torch.float16},
    )
    values = model.predict(
        [(payload["query"], text) for text in payload["texts"]],
        batch_size=payload["batch_size"],
        show_progress_bar=False,
    )
    print(json.dumps(np.asarray(values).reshape(-1).tolist()))


if __name__ == "__main__":
    main()
