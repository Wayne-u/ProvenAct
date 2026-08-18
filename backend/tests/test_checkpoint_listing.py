import pytest

from app.features.chat.api.schemas import RunRollbackCreate
from app.features.chat.api.workspace_changes import list_run_checkpoints, rollback_to_run
from app.features.chat.runs.checkpoints import create_terminal_checkpoint
from app.features.chat.runs.models import ConversationRun
from app.features.chat.scope import RunScopeSnapshot
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation
from tests.context_test_utils import message_pair
from tests.test_workspace_revert import (
    _append_second_mutation,
    _captured_run,
    _cleanup,
)


@pytest.mark.asyncio
async def test_checkpoint_list_excludes_abandoned_suffix_after_new_progress(tmp_path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        abandoned_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(abandoned_run_id)
        with SessionLocal() as session:
            await rollback_to_run(
                ids["run"], RunRollbackCreate(mode="context"), session
            )

        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            source = session.get(ConversationRun, ids["run"])
            user, assistant = message_pair(
                conversation,
                "回滚后继续",
                assistant_content="新分支完成",
                start_seq=5,
            )
            session.add_all([user, assistant])
            session.flush()
            current_run = ConversationRun(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=conversation.current_generation_id,
                user_message_id=user.id,
                assistant_message_id=assistant.id,
                status="succeeded",
                stage="done",
                model_profile_id=source.model_profile_id,
                scope_json=RunScopeSnapshot().model_dump_json(),
                workspace_root=source.workspace_root,
            )
            session.add(current_run)
            session.flush()
            conversation.active_head_run_id = current_run.id
            session.commit()
            current_run_id = current_run.id

        await create_terminal_checkpoint(current_run_id)
        with SessionLocal() as session:
            checkpoints = await list_run_checkpoints(ids["conversation"], session)

        assert [item.run_id for item in checkpoints] == [current_run_id, ids["run"]]
        assert abandoned_run_id not in {item.run_id for item in checkpoints}
    finally:
        _cleanup(workspace, ids)
