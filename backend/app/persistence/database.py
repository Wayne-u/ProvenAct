from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from ..core.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
settings.ensure_directories()
engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys = ON")
    dbapi_connection.execute("PRAGMA journal_mode = WAL")
    dbapi_connection.execute("PRAGMA busy_timeout = 5000")


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def register_models() -> None:
    from ..features.chat.context import models as context_models  # noqa: F401
    from ..features.chat.followups import models as followup_models  # noqa: F401
    from ..features.chat.runs import models as chat_models  # noqa: F401
    from ..features.projects import models as project_models  # noqa: F401
    from ..features.network import models as network_models  # noqa: F401
    from ..features.skills import storage as skill_storage  # noqa: F401
    from ..features.tasks import models as task_models  # noqa: F401
    from . import models  # noqa: F401


def init_database() -> None:
    register_models()
    from .bootstrap import initialize_application_data
    from .schema import ensure_database_schema

    ensure_database_schema(engine, Base.metadata)
    initialize_application_data()
