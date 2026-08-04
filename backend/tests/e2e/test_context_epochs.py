"""Long-running context epoch integration scenarios."""

import json
from collections import defaultdict
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.features.chat.api.schemas import RunCreate
from app.features.chat.context.models import ContextGeneration, ModelCallUsage
from app.features.chat.context.compaction import compaction_watermarks
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.runs.service import process_chat_run
from app.features.projects.models import Project
from app.ingestion.chunking import token_count, truncate_tokens
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import context_limits, serialized_tokens
from app.runtime.tools.prompt_lineage import tool_schema_hash
from app.runtime.tools.state import FINAL_ANSWER_STREAM_MARKER
from app.runtime.workspace.paths import Workspace


GOAL = "持续核对大型业务规则，保留 ALPHA 约束和每阶段里程碑，完成后给出结论"
ALPHA = "ALPHA-CONSTRAINT-MUST-SURVIVE"
MILESTONE_ONE = "MILESTONE-ONE-VERIFIED"
MILESTONE_TWO = "MILESTONE-TWO-VERIFIED"
FACT_ONLY = "FACT-ONLY-EXACT-VALUE-7C91"
FINAL_ANSWER = "两次自动 L3 后，ALPHA 约束和两个业务里程碑仍完整保留。"
BUSINESS_FILE_COUNT = 12
TEST_CONTEXT_WINDOW = 80_000


def _long_business_files(root: Path) -> None:
    target_tokens = get_settings().agent_tool_result_max_tokens - 800
    assert target_tokens >= 4_000
    payload = truncate_tokens(
        " ".join(f"requirement-{item:05d}" for item in range(3_000)),
        target_tokens,
    )
    for file_index in range(BUSINESS_FILE_COUNT):
        marker = f"business-part-{file_index:02d}"
        (root / f"{marker}.txt").write_text(
            f"{marker} {payload}",
            encoding="utf-8",
        )


def _compact_decision(index: int) -> dict:
    completed = [MILESTONE_ONE]
    if index == 2:
        completed.append(MILESTONE_TWO)
    payload = {
        "current_state": {
            "version": 1,
            "goal": GOAL,
            "constraints": [ALPHA],
            "key_findings": completed,
            "progress": {"completed": completed},
            "verification": {"passed": completed},
            "next_action": (
                "继续核对第二阶段业务分片"
                if index == 1
                else "汇总两个阶段的最终结论"
            ),
        },
        "rollup": {
            "summary": f"{ALPHA}；{'；'.join(completed)}",
            "completed": completed,
            "verification": completed,
        },
        "facts": [{"kind": "finding", "text": FACT_ONLY}],
    }
    return {
        "content": "",
        "tool_calls": [
            {
                "id": f"compact-{index}",
                "function": {
                    "name": "commit_context",
                    "arguments": json.dumps(
                        {"payload_json": json.dumps(payload, ensure_ascii=False)}
                    ),
                },
            }
        ],
    }


class _LongBusinessClient:
    instances: list["_LongBusinessClient"] = []

    def __init__(self, _profile):
        self.compactions = 0
        self.file_index = 0
        self.epoch_inputs: dict[int, list[int]] = defaultdict(list)
        self.schema_hashes: set[str] = set()
        self.__class__.instances.append(self)

    async def tool_decision_with_usage(self, messages, tools, **_kwargs):
        names = [tool["function"]["name"] for tool in tools]
        if names == ["commit_context"]:
            self.compactions += 1
            payload = json.loads(messages[-1]["content"])
            dialogue = json.dumps(payload["dialogue"], ensure_ascii=False)
            assert "business-part-" in dialogue
            if self.compactions == 2:
                existing = json.dumps(payload["existing_state"], ensure_ascii=False)
                existing_facts = json.dumps(payload["existing_facts"], ensure_ascii=False)
                assert ALPHA in existing
                assert MILESTONE_ONE in existing
                assert FACT_ONLY in existing_facts
            return _compact_decision(self.compactions), {
                "input_tokens": 20_000,
                "output_tokens": 500,
                "cached_input_tokens": 0,
            }

        schema_hash = tool_schema_hash(tools)
        self.schema_hashes.add(schema_hash)
        visible_tokens = serialized_tokens(messages) + token_count(
            json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        )
        self.epoch_inputs[self.compactions].append(visible_tokens)
        if self.compactions == 2:
            prompt = json.dumps(messages, ensure_ascii=False)
            assert ALPHA in prompt
            assert MILESTONE_ONE in prompt
            assert MILESTONE_TWO in prompt
            assert FACT_ONLY in prompt
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}{FINAL_ANSWER}",
                "tool_calls": [],
            }, {
                "input_tokens": visible_tokens,
                "output_tokens": 30,
                "cached_input_tokens": visible_tokens // 2,
            }
        if self.file_index >= BUSINESS_FILE_COUNT:
            raise AssertionError(
                f"{BUSINESS_FILE_COUNT} 个业务分片内没有完成两次自动 L3："
                f"compactions={self.compactions}, "
                f"epoch_peaks={ {key: values[-1] for key, values in self.epoch_inputs.items()} }"
            )
        path = f"business-part-{self.file_index:02d}.txt"
        call_id = f"read-business-{self.file_index:02d}"
        self.file_index += 1
        return {
            "content": f"继续核对 {path}",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(
                            {"path": path, "start_line": 1, "line_count": 1}
                        ),
                    },
                }
            ],
        }, {
            "input_tokens": visible_tokens,
            "output_tokens": 40,
            "cached_input_tokens": max(0, visible_tokens - 1_000),
        }


@pytest.mark.asyncio
async def test_same_run_survives_two_automatic_l3_epochs(monkeypatch, tmp_path):
    init_database()
    _long_business_files(tmp_path)
    _LongBusinessClient.instances.clear()
    monkeypatch.setattr(
        "app.features.chat.runs.service.ModelClient",
        _LongBusinessClient,
    )
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        profile.context_window = TEST_CONTEXT_WINDOW
        expected_target_tokens = compaction_watermarks(
            context_limits(profile).input_tokens
        )[1]
        workspace = Workspace.open(str(tmp_path))
        project = Project(
            name=f"double-l3-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        initialize_conversation_context(session, conversation)
        run = create_conversation_run(session, conversation, RunCreate(content=GOAL))
        session.commit()
        ids = run.id, conversation.id, project.id, run.initial_generation_id

    await process_chat_run(ids[0])

    client = _LongBusinessClient.instances[0]
    assert client.compactions == 2
    assert set(client.epoch_inputs) == {0, 1, 2}
    assert len(client.schema_hashes) == 1
    assert all(
        inputs == sorted(inputs)
        for inputs in client.epoch_inputs.values()
    )
    assert client.epoch_inputs[1][0] < client.epoch_inputs[0][-1]
    assert client.epoch_inputs[2][0] < client.epoch_inputs[1][-1]
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, run.assistant_message_id)
        generations = list(
            session.scalars(
                select(ContextGeneration)
                .where(
                    ContextGeneration.conversation_id == ids[1],
                    ContextGeneration.reason == "active_pressure",
                )
                .order_by(ContextGeneration.generation)
            )
        )
        usages = list(
            session.scalars(
                select(ModelCallUsage)
                .where(ModelCallUsage.run_id == run.id)
                .order_by(ModelCallUsage.call_index)
            )
        )
        assert run.id == ids[0]
        assert run.initial_generation_id == ids[3]
        assert run.context_epoch == 2
        assert run.status == "succeeded"
        assert assistant.content == FINAL_ANSWER
        assert len(generations) == 2
        assert generations[0].parent_generation_id == ids[3]
        assert generations[1].parent_generation_id == generations[0].id
        assert run.generation_id == generations[1].id
        assert all(item.source_run_id == run.id for item in generations)
        assert all(item.before_tokens >= item.trigger_tokens for item in generations)
        assert all(item.after_tokens <= item.target_tokens for item in generations)
        assert all(item.target_tokens == expected_target_tokens for item in generations)
        assert all(item.target_ratio == 30 for item in generations)
        assert all(item.tool_schema_hash == run.tool_schema_hash for item in generations)
        assert generations[0].source_group_seq < generations[1].source_group_seq
        final_state = generations[1].current_state_json
        assert ALPHA in final_state
        assert MILESTONE_ONE in final_state
        assert MILESTONE_TWO in final_state
        assert [item.purpose for item in usages].count("compaction") == 2
        assert {item.purpose for item in usages} == {"tool_decision", "compaction"}
        prefix_changes = [
            item
            for item in usages
            if item.purpose == "tool_decision" and item.cold_start_reason
        ]
        assert len(prefix_changes) == 1
        assert len(
            {
                item.prefix_hash
                for item in usages
                if item.purpose == "tool_decision"
            }
        ) == 1

        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        session.delete(run)
        session.flush()
        session.execute(delete(Message).where(Message.conversation_id == ids[1]))
        session.execute(delete(Conversation).where(Conversation.id == ids[1]))
        session.execute(delete(Project).where(Project.id == ids[2]))
        session.commit()
