from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ..core.config import get_settings

LEASE_VERSION = 1
MODEL_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")
_lock = threading.Lock()


@dataclass(frozen=True, order=True)
class LocalModelLease:
    host: str
    model: str


def _lease_path() -> Path:
    return get_settings().log_dir / "local-model-leases.json"


def _local_host(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    hostname = parsed.hostname or ""
    try:
        loopback = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        loopback = hostname.casefold() == "localhost"
    if (
        parsed.scheme not in {"http", "https"}
        or not loopback
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("本地模型地址必须是 loopback HTTP(S) 地址")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("本地模型地址端口无效") from exc
    canonical_host = hostname.casefold()
    if ":" in canonical_host:
        canonical_host = f"[{canonical_host}]"
    authority = f"{canonical_host}:{port}" if port is not None else canonical_host
    return urlunsplit((parsed.scheme, authority, "", "", ""))


def _model_name(value: str) -> str:
    model = value.strip()
    if MODEL_NAME_PATTERN.fullmatch(model) is None:
        raise ValueError("本地模型名称无效")
    return model


def _read(path: Path) -> set[LocalModelLease]:
    if not path.exists():
        return set()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("version") != LEASE_VERSION
        or not isinstance(payload.get("models"), list)
    ):
        raise ValueError("本地模型租约文件格式无效")
    leases: set[LocalModelLease] = set()
    for item in payload["models"]:
        if not isinstance(item, dict) or not isinstance(item.get("model"), str):
            raise ValueError("本地模型租约条目无效")
        try:
            model = _model_name(item["model"])
        except ValueError as exc:
            raise ValueError("本地模型租约名称无效") from exc
        leases.add(LocalModelLease(host=_local_host(str(item.get("host", ""))), model=model))
    return leases


def _write(path: Path, leases: set[LocalModelLease]) -> None:
    if not leases:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    payload = {
        "version": LEASE_VERSION,
        "models": [asdict(lease) for lease in sorted(leases)],
    }
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def register_local_model(base_url: str, model: str) -> None:
    lease = LocalModelLease(host=_local_host(base_url), model=_model_name(model))
    with _lock:
        path = _lease_path()
        leases = _read(path)
        leases.add(lease)
        _write(path, leases)


def release_local_model(base_url: str, model: str) -> None:
    lease = LocalModelLease(host=_local_host(base_url), model=_model_name(model))
    with _lock:
        path = _lease_path()
        leases = _read(path)
        leases.discard(lease)
        _write(path, leases)
