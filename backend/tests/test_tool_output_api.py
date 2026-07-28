import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ToolExecution
from app.features.tasks.models import RuntimeTask
from app.main import app
from app.persistence.database import SessionLocal
from app.runtime.tools.artifacts import artifact_metadata, persist_binary_tool_output
from tests.api_client import authenticate, create_project


def test_runtime_task_api_lists_status_and_serves_output(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "runtime-task-output-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "运行后台命令"},
        ).json()["run"]
        client.post(f"/api/runs/{run['id']}/cancel")

        storage_key = f"runs/{run['id']}/tools/background-output.log"
        path = get_settings().context_artifact_dir / storage_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("background output", encoding="utf-8")
        with SessionLocal() as session:
            task = RuntimeTask(
                run_id=run["id"],
                call_id="background-output",
                kind="shell",
                status="succeeded",
                result_json=json.dumps(
                    {
                        "shell_version": "7.6.3",
                        "exit_code": 0,
                        "elapsed_ms": 25,
                        "artifact_path": storage_key,
                    }
                ),
            )
            session.add(task)
            session.flush()
            task_id = task.id
            session.commit()

        listed = client.get(f"/api/projects/{project['id']}/tasks")
        assert listed.status_code == 200
        assert listed.json() == [
            {
                "id": task_id,
                "run_id": run["id"],
                "conversation_id": conversation["id"],
                "conversation_title": "运行后台命令",
                "call_id": "background-output",
                "kind": "shell",
                "status": "succeeded",
                "pid": None,
                "shell_version": "7.6.3",
                "exit_code": 0,
                "elapsed_ms": 25,
                "timed_out": False,
                "artifact_available": True,
                "error": "",
                "created_at": listed.json()[0]["created_at"],
                "started_at": None,
                "finished_at": None,
            }
        ]
        output = client.get(
            f"/api/projects/{project['id']}/tasks/{task_id}/output"
        )
        assert output.status_code == 200
        assert output.text == "background output"
        canceled = client.post(
            f"/api/projects/{project['id']}/tasks/{task_id}/cancel"
        )
        assert canceled.status_code == 200
        assert canceled.json()["status"] == "succeeded"
        other_project = create_project(
            client,
            tmp_path / "other-runtime-task-project",
        )
        assert client.get(f"/api/projects/{other_project['id']}/tasks").json() == []
        assert (
            client.get(
                f"/api/projects/{other_project['id']}/tasks/{task_id}/output"
            ).status_code
            == 404
        )
        assert client.get(f"/api/runs/{run['id']}/tasks").status_code == 404

        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project['id']}").status_code == 204
        assert (
            client.post(f"/api/projects/{other_project['id']}/archive").status_code
            == 200
        )
        assert (
            client.delete(f"/api/projects/{other_project['id']}").status_code
            == 204
        )


def test_shell_output_endpoint_returns_the_complete_log(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / 'shell-output-project')
        conversation = client.post(f"/api/projects/{project['id']}/conversations", json={}).json()
        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "运行命令"},
        ).json()['run']
        client.post(f"/api/runs/{run['id']}/cancel")

        execution = ToolExecution(
            run_id=run['id'],
            call_id='shell-output-test',
            tool_name='shell',
            status='completed',
        )
        with SessionLocal() as session:
            session.add(execution)
            session.flush()
            storage_key = f"runs/{run['id']}/tools/{execution.call_id}.log"
            execution.result_json = json.dumps({'artifact_path': storage_key})
            execution_id = execution.id
            session.commit()

        path = get_settings().context_artifact_dir / storage_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('first line\nlast line', encoding='utf-8')
        sha256, byte_count, artifact_tokens = artifact_metadata(storage_key)
        with SessionLocal() as session:
            session.add(
                ContextArtifact(
                    conversation_id=conversation['id'],
                    run_id=run['id'],
                    kind='tool_result',
                    storage_key=storage_key,
                    sha256=sha256,
                    byte_count=byte_count,
                    token_count=artifact_tokens,
                    media_type='text/plain; charset=utf-8',
                )
            )
            session.commit()

        response = client.get(f'/api/tool-executions/{execution_id}/output')
        assert response.status_code == 200
        assert response.text.splitlines() == ['first line', 'last line']
        assert response.headers['content-type'].startswith('text/plain')

        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project['id']}").status_code == 204


def test_binary_artifact_endpoint_preserves_pdf_bytes_and_media_type(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "pdf-output-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "读取 PDF"},
        ).json()["run"]
        client.post(f"/api/runs/{run['id']}/cancel")

        pdf = b"%PDF-1.4\nscanned fixture"
        call_id = "pdf-output-test"
        storage_key = persist_binary_tool_output(
            run["id"],
            call_id,
            pdf,
            suffix=".pdf",
        )
        sha256, byte_count, artifact_tokens = artifact_metadata(
            storage_key,
            "application/pdf",
        )
        with SessionLocal() as session:
            execution = ToolExecution(
                run_id=run["id"],
                call_id=call_id,
                tool_name="web_fetch",
                status="completed",
                result_json=json.dumps(
                    {
                        "artifact_path": storage_key,
                        "artifact_media_type": "application/pdf",
                        "artifact_byte_count": byte_count,
                    }
                ),
            )
            session.add(execution)
            session.add(
                ContextArtifact(
                    conversation_id=conversation["id"],
                    run_id=run["id"],
                    kind="tool_result",
                    storage_key=storage_key,
                    sha256=sha256,
                    byte_count=byte_count,
                    token_count=artifact_tokens,
                    media_type="application/pdf",
                )
            )
            session.flush()
            execution_id = execution.id
            session.commit()

        response = client.get(f"/api/tool-executions/{execution_id}/output")
        assert response.status_code == 200
        assert response.content == pdf
        assert response.headers["content-type"] == "application/pdf"

        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project['id']}").status_code == 204
