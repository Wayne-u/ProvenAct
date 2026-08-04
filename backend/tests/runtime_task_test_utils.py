from uuid import uuid4

from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, ModelProfile
from app.persistence.startup import init_database
from tests.context_test_utils import activate_conversation, message_pair


def conversation_runs(
    count: int = 1,
    *,
    separate_conversations: bool = False,
) -> list[str]:
    init_database()
    token = uuid4().hex
    with SessionLocal.begin() as session:
        profile = ModelProfile(
            name=f"runtime-task-profile-{token}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="runtime-task-model",
        )
        project = Project(
            name=f"runtime-task-project-{token}",
            root_path=f"C:/runtime-task-project-{token}",
            root_key=f"c:/runtime-task-project-{token}",
        )
        session.add_all([profile, project])
        session.flush()
        conversation = None
        run_ids = []
        for index in range(count):
            if conversation is None or separate_conversations:
                conversation = Conversation(
                    project_id=project.id,
                    chat_profile_id=profile.id,
                )
                activate_conversation(session, conversation)
            user, assistant = message_pair(
                conversation,
                f"task {index}",
                assistant_content="done",
                start_seq=index * 2 + 1,
            )
            session.add_all([user, assistant])
            session.flush()
            run = ConversationRun(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=conversation.current_generation_id,
                user_message_id=user.id,
                assistant_message_id=assistant.id,
                model_profile_id=profile.id,
                scope_json="{}",
                workspace_root=project.root_path,
                status="succeeded",
            )
            session.add(run)
            session.flush()
            run_ids.append(run.id)
        return run_ids
