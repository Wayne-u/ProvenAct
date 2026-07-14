from __future__ import annotations

import json
import sys
import traceback
from dataclasses import asdict
from pathlib import Path

from .parsing import parse_document


def main() -> None:
    source, artifact, output = map(Path, sys.argv[1:4])
    try:
        blocks = parse_document(source, artifact)
        payload = {"blocks": [asdict(block) for block in blocks]}
    except Exception:
        payload = {"error": traceback.format_exc()}
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
