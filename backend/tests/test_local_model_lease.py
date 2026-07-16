import json

import pytest

from app.runtime import local_model_lease


def test_local_model_leases_are_normalized_deduplicated_and_released(tmp_path, monkeypatch):
    path = tmp_path / "local-model-leases.json"
    monkeypatch.setattr(local_model_lease, "_lease_path", lambda: path)

    local_model_lease.register_local_model(
        "http://LOCALHOST:11434/v1", "qwen3-embedding:0.6b-rag"
    )
    local_model_lease.register_local_model(
        "http://127.0.0.1:11434/v1/", "qwen3-embedding:0.6b-rag"
    )

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload == {
        "version": 1,
        "models": [
            {"host": "http://127.0.0.1:11434", "model": "qwen3-embedding:0.6b-rag"},
            {"host": "http://localhost:11434", "model": "qwen3-embedding:0.6b-rag"},
        ],
    }

    local_model_lease.release_local_model(
        "http://localhost:11434/v1", "qwen3-embedding:0.6b-rag"
    )
    local_model_lease.release_local_model(
        "http://127.0.0.1:11434/v1", "qwen3-embedding:0.6b-rag"
    )
    assert not path.exists()


def test_local_model_lease_rejects_non_loopback_hosts(tmp_path, monkeypatch):
    path = tmp_path / "local-model-leases.json"
    monkeypatch.setattr(local_model_lease, "_lease_path", lambda: path)

    with pytest.raises(ValueError, match="loopback"):
        local_model_lease.register_local_model(
            "https://models.example.com/v1", "embedding-model"
        )
    assert not path.exists()


@pytest.mark.parametrize(
    ("host", "model"),
    [
        ("http://user@localhost:11434/v1", "embedding-model"),
        ("http://localhost:11434/v1", "embedding model"),
    ],
)
def test_local_model_lease_rejects_values_stop_script_cannot_validate(
    tmp_path, monkeypatch, host, model
):
    path = tmp_path / "local-model-leases.json"
    monkeypatch.setattr(local_model_lease, "_lease_path", lambda: path)

    with pytest.raises(ValueError):
        local_model_lease.register_local_model(host, model)
    assert not path.exists()


def test_local_model_lease_rejects_corrupt_state(tmp_path, monkeypatch):
    path = tmp_path / "local-model-leases.json"
    path.write_text('{"version": 2, "models": []}', encoding="utf-8")
    monkeypatch.setattr(local_model_lease, "_lease_path", lambda: path)

    with pytest.raises(ValueError, match="格式无效"):
        local_model_lease.register_local_model("http://localhost:11434/v1", "model")


def test_local_model_lease_rejects_non_object_state(tmp_path, monkeypatch):
    path = tmp_path / "local-model-leases.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(local_model_lease, "_lease_path", lambda: path)

    with pytest.raises(ValueError, match="格式无效"):
        local_model_lease.register_local_model("http://localhost:11434/v1", "model")
