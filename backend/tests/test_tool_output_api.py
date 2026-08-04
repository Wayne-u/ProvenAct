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
from tests.api_client import authenticate, create_project, post_run


def test_runtime_task_api_lists_status_and_serves_output(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "runtime-task-output-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run = post_run(
            client,
            conversation["id"],
            {"content": "运行后台命令"},
        ).json()["run"]
        client.post(f"/api/runs/{run['id']}/cancel")

        storage_key = f"runs/{run['id']}/tools/background-output.log"
        path = get_settings().context_artifact_dir / storage_key
        path.parent.mkdir(parents=True, exist_ok=True)
        complete_output = "旧输出\n" + "x" * 1100 + "\nbackground output"
        path.write_bytes(complete_output.encode("utf-8"))
        with SessionLocal() as session:
            task = RuntimeTask(
                run_id=run["id"],
                call_id="background-output",
                kind="shell",
                status="succeeded",
                execution_plan_json=json.dumps(
                    {
                        "shell_plan": {
                            "command": "Write-Output background",
                            "display_command": "Write-Output background",
                            "cwd": ".",
                            "shell_version": "7.6.3",
                        },
                        "effect": "read",
                    }
                ),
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

        listed = client.get(f"/api/conversations/{conversation['id']}/tasks")
        assert listed.status_code == 200
        assert listed.json() == [
            {
                "id": task_id,
                "run_id": run["id"],
                "call_id": "background-output",
                "kind": "shell",
                "status": "succeeded",
                "command": "Write-Output background",
                "cwd": ".",
                "effect": "read",
                "pid": None,
                "shell_version": "7.6.3",
                "exit_code": 0,
                "elapsed_ms": 25,
                "timed_out": False,
                "artifact_available": True,
                "error": "",
                "notification_run_id": None,
                "notification_consumed_at": None,
                "created_at": listed.json()[0]["created_at"],
                "started_at": None,
                "finished_at": None,
            }
        ]
        output = client.get(
            f"/api/conversations/{conversation['id']}/tasks/{task_id}/output",
            params={"max_bytes": 1024},
        )
        assert output.status_code == 200
        tail = output.json()
        assert tail["content"].endswith("background output")
        assert tail["has_more_before"] is True
        older = client.get(
            f"/api/conversations/{conversation['id']}/tasks/{task_id}/output",
            params={"before": tail["start"], "max_bytes": 1024},
        ).json()
        assert older["content"] + tail["content"] == complete_output
        stopped = client.post(
            f"/api/conversations/{conversation['id']}/tasks/{task_id}/stop"
        )
        assert stopped.status_code == 409
        other_conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        assert client.get(
            f"/api/conversations/{other_conversation['id']}/tasks"
        ).json() == []
        assert client.get(
            f"/api/conversations/{other_conversation['id']}/tasks/{task_id}/output"
        ).status_code == 404
        other_project = create_project(
            client,
            tmp_path / "other-runtime-task-project",
        )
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
        run = post_run(
            client,
            conversation["id"],
            {"content": "运行命令"},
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

        with SessionLocal.begin() as session:
            session.get(ToolExecution, execution_id).result_json = '{}'
            session.add(
                RuntimeTask(
                    run_id=run['id'],
                    call_id='shell-output-test',
                    kind='shell_join',
                    status='succeeded',
                )
            )
        task_response = client.get(f'/api/tool-executions/{execution_id}/output')
        assert task_response.status_code == 200
        assert task_response.text.splitlines() == ['first line', 'last line']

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
        run = post_run(
            client,
            conversation["id"],
            {"content": "读取 PDF"},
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
