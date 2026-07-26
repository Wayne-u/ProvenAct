from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.features.files.service import safe_relative_path
from app.features.files.storage_operations import (
    finalize_import_sessions,
    process_storage_operation,
)
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportSession,
    DocumentVersion,
    StorageOperation,
)
from tests.api_client import authenticate


def cancel_queued_ingestion_jobs(client: TestClient, knowledge_base_id: str) -> None:
    jobs = client.get("/api/jobs", params={"knowledge_base_id": knowledge_base_id}).json()
    active = [job for job in jobs if job["status"] in {"queued", "running", "canceling"}]
    assert all(job["status"] == "queued" for job in active)
    for job in active:
        canceled = client.post(f"/api/jobs/{job['id']}/cancel")
        assert canceled.status_code == 200
        assert canceled.json()["status"] == "canceled"


def test_folder_crud_cycle_protection_and_path_safety():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "文件夹测试库"}).json()
        folders = client.get(f"/api/knowledge-bases/{kb['id']}/folders").json()
        assert {item["name"] for item in folders} >= {"未分类", "Zotero"}
        system_folder = next(item for item in folders if item["name"] == "未分类")
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [system_folder["id"]]},
        ).status_code == 409

        parent = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "项目文档", "parent_id": None},
        ).json()
        child = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "时钟模块", "parent_id": parent["id"]},
        ).json()
        duplicate = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "时钟模块", "parent_id": parent["id"]},
        )
        assert duplicate.status_code == 409
        assert (
            client.patch(
                f"/api/folders/{parent['id']}", json={"parent_id": child["id"]}
            ).status_code
            == 422
        )
        renamed = client.patch(f"/api/folders/{child['id']}", json={"name": "晶振校准"})
        assert renamed.json()["name"] == "晶振校准"
        uploaded = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": parent["id"], "relative_paths": "项目文档/子目录/说明.md"},
            files={"files": ("说明.md", b"# test\ncontent", "text/markdown")},
        )
        assert uploaded.status_code == 202
        folders = client.get(f"/api/knowledge-bases/{kb['id']}/folders").json()
        assert len([item for item in folders if item["name"] == "项目文档"]) == 1
        imported_child = next(item for item in folders if item["name"] == "子目录")
        assert imported_child["parent_id"] == parent["id"]

        second = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            files={"files": ("第二份.md", b"# second\ncontent", "text/markdown")},
        )
        assert second.status_code == 202
        documents = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"]
        removed = client.post(
            "/api/trash",
            json={
                "document_ids": [item["id"] for item in documents],
                "folder_ids": [],
            },
        )
        assert removed.status_code == 204
        assert client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"] == []
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [parent["id"]]},
        ).status_code == 204
        assert (
            client.get(
                f"/api/knowledge-bases/{kb['id']}/documents?folder_id={parent['id']}"
            ).status_code
            == 404
        )
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 409
        with SessionLocal() as session:
            operations = list(
                session.scalars(
                    select(StorageOperation).where(
                        StorageOperation.knowledge_base_id == kb["id"],
                        StorageOperation.status == "queued",
                    )
                )
            )
            for operation in operations:
                process_storage_operation(session, operation)
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204

    for value in ("../secret.txt", "C:/secret.txt", "/root/secret.txt", "docs/./bad.txt"):
        with pytest.raises(ValueError):
            safe_relative_path(value)
    assert safe_relative_path("docs/manual/start.md").as_posix() == "docs/manual/start.md"


def test_purge_folder_cleans_canceled_directory_preview():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "回收站清理测试"}).json()
        folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "test", "parent_id": None},
        ).json()
        preview = client.post(
            f"/api/knowledge-bases/{kb['id']}/directory-imports/preview",
            data={"folder_id": folder["id"], "relative_paths": "资料/说明.md"},
            files={"files": ("说明.md", b"# preview", "text/markdown")},
        ).json()
        assert client.delete(f"/api/directory-imports/{preview['id']}").status_code == 204
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [folder["id"]]},
        ).status_code == 204
        assert client.post(
            "/api/trash/purge",
            json={"document_ids": [], "folder_ids": [folder["id"]]},
        ).status_code == 202

        with SessionLocal() as session:
            operation = session.scalar(
                select(StorageOperation).where(
                    StorageOperation.operation == "purge_folder",
                    StorageOperation.status == "queued",
                    StorageOperation.payload_json.contains(folder["id"]),
                )
            )
            assert operation
            process_storage_operation(session, operation)
            assert session.get(DocumentFolder, folder["id"]) is None
            assert session.get(DocumentImportSession, preview["id"]) is None

        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_document_source_and_reveal(monkeypatch, tmp_path: Path):
    opened: list[tuple[Path, bool]] = []
    monkeypatch.setattr(
        "app.features.rag.source_routes.reveal_in_file_manager",
        lambda path, *, select_file=False: opened.append((path, select_file)),
    )
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "资料打开测试"}).json()
        assert client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            files={"files": ("说明.md", b"# open", "text/markdown")},
        ).status_code == 202
        document = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"][0]
        source = client.get(f"/api/documents/{document['id']}/source")
        assert source.status_code == 200
        assert source.content == b"# open"
        assert client.post(f"/api/documents/{document['id']}/reveal").status_code == 204
        assert len(opened) == 1
        assert opened[0][0].is_file()
        assert opened[0][1] is True
        external = tmp_path / "project-secret.md"
        external.write_text("do not expose", encoding="utf-8")
        version_id = client.get(
            f"/api/documents/{document['id']}/versions"
        ).json()[0]["id"]
        with SessionLocal() as session:
            stored_document = session.get(Document, document["id"])
            stored_version = session.get(DocumentVersion, version_id)
            stored_document.stored_path = str(external)
            stored_version.stored_path = str(external)
            session.commit()
        assert client.get(f"/api/documents/{document['id']}/source").status_code == 409
        assert client.post(f"/api/documents/{document['id']}/reveal").status_code == 409
        assert client.post(
            f"/api/documents/{document['id']}/versions/{version_id}/restore"
        ).status_code == 409
        assert external.read_text(encoding="utf-8") == "do not expose"
        cancel_queued_ingestion_jobs(client, kb["id"])
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_file_management_tags_versions_trash_and_directory_preview():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "文件管理综合测试"}).json()
        first_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "研发", "parent_id": None},
        ).json()
        second_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "归档", "parent_id": None},
        ).json()
        uploaded = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"]},
            files={"files": ("说明.md", b"# first", "text/markdown")},
        )
        assert uploaded.status_code == 202
        document = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"][0]
        assert document["primary_folder_id"] == first_folder["id"]
        assert document["version_count"] == 1

        conflict = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"]},
            files={"files": ("说明.md", b"# replacement", "text/markdown")},
        )
        assert conflict.status_code == 409
        copied = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"], "conflict_mode": "copy"},
            files={"files": ("说明.md", b"# copy", "text/markdown")},
        )
        assert copied.status_code == 202

        tag = client.post(
            f"/api/knowledge-bases/{kb['id']}/tags", json={"name": "重点"}
        ).json()
        assert (
            client.post(
                "/api/documents/tags",
                json={
                    "document_ids": [document["id"]],
                    "add_tag_ids": [tag["id"]],
                    "remove_tag_ids": [],
                },
            ).status_code
            == 204
        )
        assert (
            client.post(
                "/api/documents/move",
                json={"document_ids": [document["id"]], "folder_id": second_folder["id"]},
            ).status_code
            == 204
        )
        filtered = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents?tag_id={tag['id']}"
        ).json()
        assert [item["id"] for item in filtered["items"]] == [document["id"]]
        listed_tags = client.get(f"/api/knowledge-bases/{kb['id']}/tags")
        assert listed_tags.status_code == 200
        assert listed_tags.json()[0]["document_count"] == 1

        assert client.post(
            "/api/trash",
            json={"document_ids": [document["id"]], "folder_ids": []},
        ).status_code == 204
        assert not any(
            item["id"] == document["id"]
            for item in client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"]
        )
        trashed = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents?trash=true"
        ).json()["items"]
        assert any(item["id"] == document["id"] for item in trashed)
        assert (
            client.post(
                "/api/trash/restore",
                json={"document_ids": [document["id"]], "folder_ids": []},
            ).status_code
            == 204
        )

        child_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "子目录", "parent_id": second_folder["id"]},
        ).json()
        assert client.post(
            "/api/documents/move",
            json={"document_ids": [document["id"]], "folder_id": child_folder["id"]},
        ).status_code == 204
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [second_folder["id"]]},
        ).status_code == 204
        trashed_folders = client.get(
            f"/api/knowledge-bases/{kb['id']}/trash/folders"
        ).json()
        assert {item["id"] for item in trashed_folders} == {
            second_folder["id"],
            child_folder["id"],
        }
        assert next(
            item for item in trashed_folders if item["id"] == child_folder["id"]
        )["parent_id"] == second_folder["id"]
        folder_trash = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents",
            params={"trash": "true", "folder_id": second_folder["id"]},
        ).json()["items"]
        assert any(item["id"] == document["id"] for item in folder_trash)
        assert client.post(
            "/api/trash/restore",
            json={"document_ids": [], "folder_ids": [second_folder["id"]]},
        ).status_code == 204

        preview = client.post(
            f"/api/knowledge-bases/{kb['id']}/directory-imports/preview",
            data={
                "folder_id": first_folder["id"],
                "relative_paths": "资料集/子目录/目录资料.md",
            },
            files={"files": ("目录资料.md", b"# directory", "text/markdown")},
        )
        assert preview.status_code == 201
        assert preview.json()["summary"] == {"new": 1}
        assert (
            client.post(f"/api/directory-imports/{preview.json()['id']}/apply").status_code
            == 202
        )
        cancel_queued_ingestion_jobs(client, kb["id"])
        with SessionLocal() as session:
            assert finalize_import_sessions(session) == 1
            session.commit()
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204
